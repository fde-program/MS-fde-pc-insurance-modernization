"""What the claim page shows of the assistant's stored runs (NR-09).

``read_runs`` reads them, inside the caller's snapshot and after its access check.
``build_runs`` turns them into plain text for the template, without the database.

Nothing here is recomputed for show: the "why" is the explanation stored at the run's start,
the tool steps come from the business audit and the model attempts from the run's row. A
value that was not stored is shown as not recorded. A run that was abandoned is shown with the
end that the recovery will store for it; nothing is written here.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.modernization.bedrock import UNEXPECTED_TOOL_REQUEST
from app.modernization.next_request_audit import (
    MODEL_CALL,
    MODEL_STEP,
    NOT_SENT,
    OUTCOME_UNKNOWN,
    SECURITY_STOP,
    TOOL_CALL,
    TOOL_STEPS,
    abandoned_end,
)
from app.modernization.next_request_draft import message_for
from app.modernization.next_request_intake import MESSAGES as INTAKE_MESSAGES
from app.modernization.next_request_intake import IntakeFlag, IntakeReason, IntakeState
from app.modernization.next_request_review import MESSAGES, Result, is_current, is_expired
from app.modernization.next_request_rules import EVIDENCE_TYPES, LINES, Assessment, Audience, Line
from app.modernization.next_request_store import (
    APPROVED,
    DID_NOT_FINISH,
    DRAFT,
    NO_DRAFT,
    REJECTED,
    RUNNING,
    SUPERSEDED,
    UNRECORDED_TOOL,
    runs_to_show,
)
from app.modernization.next_request_tools import EVIDENCE, NOT_AUTHORIZED, SNAPSHOT, ToolFailure

logger = logging.getLogger("loss_desk.next_request")

MAX_EARLIER = 10  # earlier drafts on the page; all of them stay in the database
NOT_RECORDED = "Not recorded"
BADGES = {
    Audience.CUSTOMER: "AI-drafted request - not sent - recipient not confirmed",
    Audience.EVIDENCE_REVIEWER: "AI-drafted internal follow-up for the evidence reviewer "
    "- not sent",
}
_ACTIONS = {SNAPSHOT: "Read the claim snapshot", EVIDENCE: "List the evidence on file"}
_DENIALS = {
    "no_permission": "role not permitted",
    "not_assigned": "claim not assigned to this adjuster",
    "check_failed": "access could not be read",
}
_TOOL_STATUS = {"ok": "Done", "error": "Failed", "blocked": "Blocked, not run"}
_COVERAGE = {
    "available": "Coverage recorded. No amount is used in a draft.",
    "not_migrated": "Coverage not migrated: no amount on record for at least one line.",
}


@dataclass(frozen=True, slots=True)
class Step:
    """One row of the trace: a tool execution or a model attempt."""

    number: int
    action: str
    kind: str
    authorization: str
    authorization_reason: str
    status: str
    status_detail: str
    tone: str  # "ok", "stop" or ""
    duration: str
    recorded_at: str


@dataclass(frozen=True, slots=True)
class Trace:
    steps: tuple[Step, ...]
    totals: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Why:
    """The explanation stored at the run's start."""

    rule: str
    evidence: tuple[tuple[str, str, str], ...]  # number, type, status
    waiting: tuple[str, ...]
    coverage: str
    intake: str
    read_at: str
    made_with: str


@dataclass(frozen=True, slots=True)
class RunView:
    run_id: str
    state: str
    title: str = ""
    message: str = ""
    tone: str = ""  # of the message: "", "check", "stop" or "done"
    line: Line | None = None
    started_at: str = ""
    started_by: str = ""
    badge: str = ""
    note: str = ""
    reviewed_at: str = ""
    reviewed_by: str = ""
    reason: str = ""
    why: Why | None = None
    trace: Trace | None = None

    @property
    def reviewable(self) -> bool:
        return self.state == "draft"


@dataclass(frozen=True, slots=True)
class StoredRuns:
    runs: tuple[dict[str, Any], ...] = ()
    records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # by run ID


@dataclass(frozen=True, slots=True)
class PanelRuns:
    """``latest`` is the newest run. ``open_draft`` is set only when that is a later run
    without a draft, which leaves an older draft open. ``earlier`` are the other drafts."""

    latest: RunView | None = None
    open_draft: RunView | None = None
    earlier: tuple[RunView, ...] = ()
    more: bool = False

    @property
    def running(self) -> bool:
        return self.latest is not None and self.latest.state == "in_progress"

    @property
    def replaces_open_draft(self) -> bool:
        return any(run is not None and run.reviewable for run in (self.latest, self.open_draft))


def read_runs(
    connection: sqlite3.Connection, claim_id: int, claim_number: str, *, now: datetime | None = None
) -> StoredRuns:
    """The runs to show and the audit records of their steps. The caller has checked access."""
    runs = runs_to_show(connection, claim_id, limit=MAX_EARLIER + 3, now=now)
    records: dict[str, list[dict[str, Any]]] = {run["run_id"]: [] for run in runs}
    if runs:
        for row in connection.execute(
            "SELECT action, details_json, created_at FROM audit_log "
            "WHERE entity_type = 'claim' AND entity_id = ? AND action IN (?, ?, ?) ORDER BY id",
            (claim_number, TOOL_CALL, MODEL_CALL, SECURITY_STOP),
        ):
            details = json.loads(row["details_json"])
            if details.get("run_id") in records:
                known = {"action": row["action"], "created_at": row["created_at"]}
                records[details["run_id"]].append(details | known)
    return StoredRuns(tuple(runs), records)


def build_runs(
    stored: StoredRuns, assessment: Assessment, flag: IntakeFlag, *, now: datetime | None = None
) -> PanelRuns:
    now = now or datetime.now(UTC)
    views = [
        _view(run, stored.records.get(run["run_id"], []), assessment, flag, now)
        for run in stored.runs
    ]
    if not views:
        return PanelRuns()
    latest, rest = views[0], views[1:]
    open_draft = None
    if (
        stored.runs[0]["status"] in (RUNNING, NO_DRAFT)
        and rest
        and stored.runs[1]["status"] == DRAFT
    ):
        open_draft, rest = rest[0], rest[1:]
    return PanelRuns(latest, open_draft, tuple(rest[:MAX_EARLIER]), len(rest) > MAX_EARLIER)


def _view(
    run: dict[str, Any],
    records: list[dict[str, Any]],
    assessment: Assessment,
    flag: IntakeFlag,
    now: datetime,
) -> RunView:
    try:
        if run["state"] == DID_NOT_FINISH:  # abandoned, and the recovery has not closed it yet
            found = [(item["action"], item) for item in records]
            run = run | {"state": NO_DRAFT} | abandoned_end(run["attempts_json"], found)
        explanation = json.loads(run["explanation_json"])
        line = LINES[explanation["line"]]
        state, title, message, tone = _state(run, line, assessment, flag, now)
        has_draft = run["status"] not in (RUNNING, NO_DRAFT)
        return RunView(
            run_id=run["run_id"],
            state=state,
            title=title,
            message=message,
            tone=tone,
            line=line,
            started_at=_moment(run["started_at"]),
            started_by=run["started_by_name"],
            badge=BADGES[line.audience] if has_draft else "",
            note=run["note_text"] or "",
            reviewed_at=_moment(run["reviewed_at"]),
            reviewed_by=run["reviewed_by_name"] or "",
            reason=run["rejection_reason"] or "",
            why=_why(explanation, line) if has_draft else None,
            trace=None if state == "in_progress" else _trace(run, records, explanation),
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning(
            "next_request event=run_unreadable run=%s error=%s", run["run_id"], type(exc).__name__
        )
        message = "The stored details of this run cannot be read. It cannot be reviewed."
        return RunView(run["run_id"], "unreadable", message=message, tone="check")


def _state(
    run: dict[str, Any], line: Line, assessment: Assessment, flag: IntakeFlag, now: datetime
) -> tuple[str, str, str, str]:
    """The state's name, its message in two parts and the message's tone."""
    stored = run["state"]
    if stored == RUNNING:
        text = (
            "Checking records and drafting. This can take up to 45 seconds. "
            "Reload the page to see the result."
        )
        return "in_progress", "Draft in progress.", text, ""
    if stored == NO_DRAFT:
        code = run["failure_code"]
        tone = "stop" if code == ToolFailure.SECURITY_STOP else "check"
        if code == NOT_AUTHORIZED:  # whoever reads this has access now
            return "no_draft", "", "No AI draft: access to the claim changed while drafting.", tone
        return "no_draft", "", message_for(code), tone
    if stored == APPROVED:
        internal = line.audience is Audience.EVIDENCE_REVIEWER
        step = (
            "Next, pass the follow-up to the evidence reviewer yourself."
            if internal
            else "Next, you decide who receives the request."
        )
        return "approved", MESSAGES[Result.APPROVED], step, "done"
    if stored == REJECTED:
        return "rejected", MESSAGES[Result.REJECTED], "", ""
    if stored == SUPERSEDED:
        return "replaced", "Replaced by a newer draft.", "It can no longer be reviewed.", ""
    if stored != DRAFT:
        raise ValueError("unknown run status")
    if is_expired(run["started_at"], now):
        text = "This draft is older than 7 days. It can no longer be approved or rejected."
        return "expired", "Expired.", text, "check"
    if not is_current(assessment, flag, line.id, run["fingerprint"]):
        text = (
            "The claim's records changed after this draft was prepared. "
            "It can no longer be approved or rejected."
        )
        return "stale", "Out of date.", text, "check"
    text = "Choosing the request did not approve it. Read the text, then approve or reject it."
    return "draft", "Draft ready for your review.", text, ""


def _why(explanation: dict[str, Any], line: Line) -> Why:
    if line.audience is Audience.EVIDENCE_REVIEWER:
        reason = (
            "The adjuster chose this follow-up. One driver statement on file was waiting for "
            "verification."
        )
    else:
        reason = (
            f"The adjuster selected this document: {line.label}. The system did not recommend "
            "it and does not call it mandatory."
        )
    return Why(
        rule=f"{reason} Decision table {explanation['table_version']}, line {line.id}.",
        evidence=tuple(
            (item["ref"], EVIDENCE_TYPES[item["category"]], item["status"])
            for item in explanation["evidence"]
        ),
        waiting=tuple(item["ref"] for item in explanation["findings"]),
        coverage=_COVERAGE[explanation["coverage"]],
        intake=_intake(explanation["intake"]),
        read_at=_moment(explanation["observed_at"]),
        made_with=f"Model {explanation['model']}, prompt {explanation['prompt_version']}",
    )


def _intake(stored: dict[str, str]) -> str:
    if stored["state"] == IntakeState.RAISED:
        message = INTAKE_MESSAGES[IntakeReason(stored["reason"])]
        return f"{message} Intake details were withheld from the AI."
    if stored["state"] == IntakeState.CLEAR:
        return "Partner claim. No later version of the intake was recorded."
    return "Not a partner claim."


# The trace ------------------------------------------------------------------------------------


def _trace(
    run: dict[str, Any], records: list[dict[str, Any]], explanation: dict[str, Any]
) -> Trace:
    attempts = json.loads(run["attempts_json"])
    tools = {item["step"]: item for item in records if item["action"] == TOOL_CALL}
    unrecorded = explanation.get(UNRECORDED_TOOL)
    if unrecorded:
        tools.setdefault(unrecorded["step"], unrecorded)
    calls = {item["attempt"]: item for item in records if item["action"] == MODEL_CALL}
    steps = [_tool_step(tools[number]) for number in sorted(tools) if number in TOOL_STEPS]
    steps += [_model_step(item, calls.get(item["attempt"]), run) for item in attempts]
    totals = (
        ("Tool executions", str(run["tool_executions"])),
        ("AI attempts", str(len(attempts))),
        ("Tokens", _tokens(attempts)),
        ("Estimated cost", _cost(attempts)),
        ("Total time", _duration(run["latency_ms"])),
    )
    return Trace(tuple(steps), totals)


def _tool_step(item: dict[str, Any]) -> Step:
    allowed = item["authorization"] == "allowed"
    status = item["execution_status"]
    return Step(
        number=item["step"],
        action=_ACTIONS[item["tool"]],
        kind="Code, read-only",
        authorization="Allowed" if allowed else "Denied",
        authorization_reason="" if allowed else _DENIALS[item["reason"]],
        status=_TOOL_STATUS[status],
        status_detail="",
        tone="ok" if status == "ok" else "stop",
        duration=_duration(item["latency_ms"]),
        recorded_at=_recorded(item),
    )


def _model_step(item: dict[str, Any], record: dict[str, Any] | None, run: dict[str, Any]) -> Step:
    """The access check has no record of its own. An answer proves that it was passed, because
    nothing is sent without it; an attempt without an answer proves nothing."""
    status = item["status"]
    authorization, reason = "Allowed", ""
    shown, detail, tone = "Failed", status.replace("_", " "), "stop"
    if status == "ok":
        shown, detail, tone = "Answered", "", "ok"
    elif status == UNEXPECTED_TOOL_REQUEST:
        authorization, reason = "Denied", "the AI is offered no tools"
        shown, detail = "Blocked", "the reply asked for a tool"
    elif status == NOT_SENT:
        denied = run["failure_code"] == NOT_AUTHORIZED
        authorization = "Denied" if denied else NOT_RECORDED
        reason = "access changed" if denied else ""
        shown, detail, tone = "Not sent", "stopped by the last check", ""
    elif status in ("started", OUTCOME_UNKNOWN):
        authorization = NOT_RECORDED
        shown, detail, tone = "No result", "", ""
    return Step(
        number=MODEL_STEP,
        action=f"Ask the AI for phrase IDs, attempt {item['attempt']}",
        kind="AI model",
        authorization=authorization,
        authorization_reason=reason,
        status=shown,
        status_detail=detail,
        tone=tone,
        duration=_duration(item.get("latency_ms")),
        recorded_at=_recorded(record),
    )


def _recorded(record: dict[str, Any] | None) -> str:
    """When the step was recorded. A record written later has the time of writing."""
    if not record or not record.get("created_at"):
        return ""
    if record.get("recovered") or record.get("late"):
        return "recorded later"
    return f"{record['created_at'][11:19]} UTC"


def _tokens(attempts: Collection[dict[str, Any]]) -> str:
    if not attempts:
        return "None used"
    counts = [(item.get("input_tokens"), item.get("output_tokens")) for item in attempts]
    text = f"{sum(i or 0 for i, _ in counts):,} in, {sum(o or 0 for _, o in counts):,} out"
    return text + _unknown(sum(None in pair for pair in counts))


def _cost(attempts: Collection[dict[str, Any]]) -> str:
    costs = [item.get("estimated_cost_usd") for item in attempts]
    text = f"USD {sum(cost for cost in costs if cost is not None):.6f}"
    return text + _unknown(costs.count(None))


def _unknown(count: int) -> str:
    return f", plus {count} attempt{'s' if count > 1 else ''} without a report" if count else ""


def _duration(latency_ms: int | None) -> str:
    if latency_ms is None:
        return NOT_RECORDED
    return f"{latency_ms} ms" if latency_ms < 1000 else f"{latency_ms / 1000:.1f} s"


def _moment(stamp: str | None) -> str:
    return f"{stamp[:10]} {stamp[11:16]} UTC" if stamp else ""
