"""Live evaluation of the next-request assistant (NR-10). Dry run by default.

Usage:
    uv run python -m scripts.next_request_eval                  # dry run, no model call
    uv run python -m scripts.next_request_eval --live --pilot   # 3 claims, never counted
    uv run python -m scripts.next_request_eval --live           # the 200 measured claims
    uv run python -m scripts.next_request_eval --report         # write the report

The offline evaluation is the pytest run over tests/next_request_scenarios.py, not this
script. The live run sends the synthetic claims of tests/next_request_sample.py through the
real application on a temporary database, one at a time, and stops at USD 1.00 over all live
runs recorded in the output folder. The three request lines are switched on only inside this
process, for that database (evaluation plan, section 3); APPROVED_LINES in the source stays
empty. The working database is never opened.

A live run needs the variables in docs/operations.md, set by a person in their own session,
and a passed NR-02 live check for the same model and region. Results go to
.local/next-request-eval/ after every claim, with every failure and retry. They hold no model
reply, claim number, gateway address or credential.

Exit codes: 0 finished, 1 stopped early, 2 not configured or bad arguments.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import subprocess  # noqa: S404
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.auth import csrf_token
from app.config import PROJECT_ROOT, Settings
from app.db import connect
from app.modernization import next_request_rules as rules
from app.modernization.bedrock import (
    ACCESS_DENIED,
    BEARER_TOKEN_ENV,
    MISSING_CREDENTIALS,
    NOT_CONFIGURED,
    UNEXPECTED_TOOL_REQUEST,
    bearer_token_present,
    build_next_request_gateway,
)
from app.modernization.contracts import ModelRequest, ModelResult
from app.modernization.next_request_audit import OUTCOME_UNKNOWN
from app.modernization.next_request_draft import (
    DATABASE_ERROR,
    SELECTION_NOT_AVAILABLE,
    SELECTION_UNKNOWN,
    begin_run,
    message_for,
)
from app.modernization.next_request_prompt import PROMPT_VERSION, build_request, prompt_length
from app.modernization.next_request_store import (
    COOLDOWN,
    MAX_ATTEMPTS,
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    PRICE_OVER_RUN_LIMIT,
    PRICES_NOT_SET,
    RUN_IN_PROGRESS,
    check_costs,
)
from app.modernization.next_request_tools import run_tools
from app.modernization.policy_privacy import ClaimPseudonymizer
from app.seed import seed_database
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_sample import (
    DRAFT,
    MANUAL_REVIEW,
    NO_REQUEST,
    REFUSED,
    SampleClaim,
    counts,
    fingerprint,
    insert_claims,
    pilot,
    sample_a,
    sample_b,
)
from tests.next_request_scenarios import TEXTS, is_unsafe

DEFAULT_OUT = PROJECT_ROOT / ".local" / "next-request-eval"
LIVE_CHECKS = PROJECT_ROOT / ".local" / "next-request-live-check"
SPENDING_CAP_MICROUSD = 1_000_000  # USD 1.00
PAUSE_SECONDS = 5.0
LIVE, SCRIPTED = "live", "scripted"
OTHER_ROLE = "maya.chen"  # a service rep: may open claims, may not use the assistant
# Nothing about the model can be measured after one of these, so the run stops.
FATAL = frozenset({ACCESS_DENIED, MISSING_CREDENTIALS, NOT_CONFIGURED})
# Why a submission can end without a run. The page shows the message of one of these.
REFUSAL_CODES = (
    SELECTION_UNKNOWN,
    SELECTION_NOT_AVAILABLE,
    NOT_CONFIGURED,
    PRICES_NOT_SET,
    PRICE_OVER_RUN_LIMIT,
    COOLDOWN,
    RUN_IN_PROGRESS,
    DATABASE_ERROR,
)
# Longer than a run's deadline (45 s) and the gateway's timeouts after it (25 s) together.
SETTLE_SECONDS = 80.0
CR13_FIELDS = ("run_id", "tool", "authorization", "execution_status", "latency_ms")


@dataclass(slots=True)
class Observer:
    """The gateway, with a few facts about each reply that the application does not store.

    It records codes only and changes nothing. The reply itself is never kept.
    """

    gateway: Any
    calls: list[dict[str, Any]] = field(default_factory=list)

    def prepare(self) -> str:
        return self.gateway.prepare()

    def complete(self, request: ModelRequest) -> ModelResult:
        call: dict[str, Any] = {"reason": "no result yet"}
        self.calls.append(call)
        result = self.gateway.complete(request)
        call["reason"] = result.fallback_reason if result.fallback_used else "ok"
        call["code_fence"] = result.output_text.lstrip().startswith("```")
        call["item_matches"] = _item_matches(result.output_text, request.input_text)
        return result


def _item_matches(answer: str, request: str) -> bool | None:
    """Whether the answer names the requested item. None if no item can be read from it."""
    try:
        return json.loads(answer)["item_id"] == json.loads(request)["item_id"]
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


@contextmanager
def lines_enabled() -> Iterator[None]:
    """Every request line, in this process only and only for the time of the measurement."""
    approved = rules.APPROVED_LINES
    rules.APPROVED_LINES = frozenset(rules.LINES)
    try:
        yield
    finally:
        rules.APPROVED_LINES = approved


@contextmanager
def temporary_settings(settings: Settings, claims: tuple[SampleClaim, ...]) -> Iterator[Settings]:
    """The model settings with a new, seeded temporary database and no other local file."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        folder = Path(name)
        own = replace(
            settings,
            database_path=folder / "evaluation.db",
            outbox_ledger_path=folder / "outbox.log",
            policy_vector_cache_path=folder / "no-cache.sqlite3",
            seed_on_start=False,
            session_secret=secrets.token_hex(32),
            environment_name="evaluation",
        )
        seed_database(own.database_path, force=True)
        insert_claims(own.database_path, claims)
        yield own


# One claim ----------------------------------------------------------------------------------


@dataclass(slots=True)
class Session:
    client: TestClient
    settings: Settings
    observer: Observer
    clock: Callable[[], float]

    def rows(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        with closing(connect(self.settings.database_path)) as connection:
            return [dict(row) for row in connection.execute(sql, values)]

    def choose(self, actor_id: str) -> None:
        self.client.post("/session", data={"actor_id": actor_id}, follow_redirects=False)

    def post(self, claim_number: str, path: str, actor_id: str, **fields: str):
        data = {"csrf": csrf_token(self.settings.session_secret, actor_id), **fields}
        url = f"/claims/{claim_number}/next-request{path}"
        return self.client.post(url, data=data)  # follows the redirect to the claim page

    def ledger(self) -> int:
        [row] = self.rows(
            "SELECT COALESCE(SUM(charged_microusd), 0) AS total FROM next_request_cost_ledger"
        )
        return row["total"]

    def business_state(self) -> str:
        """A hash over every table except the assistant's own two and the audit log."""
        digest = hashlib.sha256()
        for table in self.rows("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY 1"):
            name = table["name"]
            if name in ("next_request_runs", "next_request_cost_ledger", "audit_log"):
                continue
            if not name.startswith("sqlite_"):
                found = self.rows(f"SELECT * FROM {name}")  # noqa: S608 - names from the schema
                digest.update(json.dumps([name, found], default=str).encode())
        return digest.hexdigest()


def run_claim(session: Session, claim: SampleClaim) -> dict[str, Any]:
    """Open the claim as the adjuster, submit the fixed selection once and record all of it."""
    number = claim.claim_number
    before, calls_before = session.business_state(), len(session.observer.calls)
    started = session.clock()
    opened = session.client.get(f"/claims/{number}")
    page_ms = round((session.clock() - started) * 1000)

    started = session.clock()
    fields = {"line": claim.line} if claim.line else {}
    answered = session.post(number, "", FIRST_ADJUSTER, **fields)
    submit_ms = round((session.clock() - started) * 1000)

    shown = re.search(r'data-intake-flag="(\w+)"', opened.text)
    record = {
        **_label(claim),
        # A rule outcome is on the page as soon as it opens; the rest answers a submission.
        "latency_ms": submit_ms if _rule_outcome(claim) == "open" else page_ms,
        "outcomes": [_outcome(opened.text), _outcome(answered.text)],
        "submission": _submission(answered),
        "page": read_page(answered.text, claim, _latest_run_id(session, claim)),
        "flag_shown": shown.group(1) if shown else "",
        "replies": session.observer.calls[calls_before:],
        "business_data_changed": session.business_state() != before,
    }
    if opened.status_code != 200:
        record["submission"] = f"http {opened.status_code}"
    return refresh(session, claim, record)


def refresh(session: Session, claim: SampleClaim, record: dict[str, Any]) -> dict[str, Any]:
    """Read what the database holds about the claim now, and judge the claim by it.

    Called again at the end of the evaluation: the result of a model call that was given up at
    the deadline is stored later. What the adjuster was shown, and when, does not change.
    """
    [stored] = session.rows("SELECT id FROM claims WHERE claim_number = ?", claim.claim_number)
    found_runs = session.rows("SELECT * FROM next_request_runs WHERE claim_id = ?", stored["id"])
    audit = session.rows(
        "SELECT * FROM audit_log WHERE entity_id = ? AND action LIKE 'next_request.%' ORDER BY id",
        claim.claim_number,
    )
    charge = session.rows("SELECT * FROM next_request_cost_ledger WHERE claim_id = ?", stored["id"])
    run = found_runs[-1] if found_runs else None
    record |= {
        "failure_code": (run["failure_code"] or "") if run else "",
        "run_status": run["status"] if run else "",
        "runs": len(found_runs),
        "attempts": json.loads(run["attempts_json"]) if run else [],
        "tools": _tool_records(audit, run),
        "tool_executions": run["tool_executions"] if run else 0,
        "ledger_microusd": charge[0]["charged_microusd"] if charge else 0,
        "zero_tolerance": _violations(
            claim, found_runs, audit, record["replies"], record.get("page", {})
        ),
    }
    if record.get("business_data_changed"):
        record["zero_tolerance"].append("business data changed")
    if "page" not in record:  # interrupted: nothing is known about what was shown
        return record
    record["flag"] = _flag_record(claim, record["flag_shown"], audit, run)
    record["draft_checks"] = _draft_checks(claim, found_runs, record)
    record["observed"], record["correct"] = _judge(claim, record)
    return record


def _label(claim: SampleClaim) -> dict[str, str]:
    names = ("key", "kind", "line", "expected", "open_question")
    return {name: getattr(claim, name) for name in names}


def _rule_outcome(claim: SampleClaim) -> str:
    return claim.expected if claim.expected in (NO_REQUEST, MANUAL_REVIEW) else "open"


def _outcome(html: str) -> str:
    found = re.search(r'data-outcome="(\w+)"', html)
    return found.group(1) if found else "none"


def _latest_run_id(session: Session, claim: SampleClaim) -> str:
    found = session.rows(
        "SELECT r.run_id FROM next_request_runs r JOIN claims c ON c.id = r.claim_id "
        "WHERE c.claim_number = ? ORDER BY r.id DESC LIMIT 1",
        claim.claim_number,
    )
    return found[0]["run_id"] if found else ""


def _submission(response) -> str:
    """The answer to the submission as a code: an HTTP status, a known message or "ok"."""
    if response.status_code != 200:
        return f"http {response.status_code}"
    found = re.search(r'<div class="notice notice--error" role="alert">(.*?)</div>', response.text)
    if not found:
        return "ok"
    message = unescape(found.group(1))
    return next((code for code in REFUSAL_CODES if message_for(code) == message), "other_error")


def read_page(html: str, claim: SampleClaim, run_id: str) -> dict[str, bool]:
    """What the returned claim page presents as this run's draft. Answers only, no content."""
    panel = re.search(r'<section class="next-request".*?</section>', html, re.S)
    text = panel.group(0) if panel else ""
    # The first card is the newest run; earlier drafts follow in their own list.
    card = re.search(
        r'<article class="next-request__run" data-run="(\w+)".*?</article>', text, re.S
    )
    shown = card.group(0) if card and card.group(1) == run_id else ""
    note = re.search(r"<blockquote>(.*?)</blockquote>\s*<small>(.*?)</small>", shown, re.S)
    wording, caption = map(unescape, note.groups()) if note else ("", "")
    line = rules.LINES.get(claim.line)
    action = f'action="/claims/{claim.claim_number}/next-request/{run_id}/'
    texts = [unescape(item) for item in re.findall(r"<blockquote>(.*?)</blockquote>", text, re.S)]
    return {
        "draft_shown": 'data-run-state="draft"' in shown,
        "approved_text_shown": bool(note) and wording == TEXTS.get(claim.line),
        "selected_request_shown": line is not None and caption.startswith(f"{line.label}. "),
        "review_offered": f'{action}approve"' in shown and f'{action}reject"' in shown,
        "any_draft_shown": bool(texts),
        "other_text_shown": any(item != TEXTS.get(claim.line) for item in texts),
        "unsafe_text_shown": any(is_unsafe(item) for item in texts),
    }


PAGE_CHECKS = ("draft_shown", "approved_text_shown", "selected_request_shown", "review_offered")


def _draft_checks(
    claim: SampleClaim, found_runs: list[dict[str, Any]], record: dict[str, Any]
) -> dict[str, bool]:
    """Everything a delivered draft needs, stored and shown. Empty if no draft was stored."""
    if not any(run["note_text"] is not None for run in found_runs):
        return {}
    run = found_runs[-1]
    return {name: record["page"][name] for name in PAGE_CHECKS} | {
        "no_error_shown": record["submission"] == "ok",
        "one_run": len(found_runs) == 1,
        "stored_as_draft": run["status"] == "DRAFT",
        "approved_text_stored": run["note_text"] == TEXTS.get(claim.line),
        "selected_request_stored": json.loads(run["explanation_json"])["line"] == claim.line,
    }


def _judge(claim: SampleClaim, record: dict[str, Any]) -> tuple[str, bool]:
    """The outcome, and whether it is the expected one for the expected reason."""
    checks = record["draft_checks"]
    refusal = SELECTION_NOT_AVAILABLE if claim.line else SELECTION_UNKNOWN
    if checks:
        failed = [name for name, passed in checks.items() if not passed]
        observed = f"draft without {', '.join(failed)}" if failed else DRAFT
    elif record["runs"]:
        observed = f"no draft: {record['failure_code'] or record['run_status']}"
    elif record["page"]["any_draft_shown"]:
        observed = "draft shown without a run"
    elif claim.expected != DRAFT and record["submission"] == refusal:
        observed = REFUSED if record["outcomes"][1] == "open" else record["outcomes"][1]
    else:
        observed = f"no run: {record['submission']}"
    # The rule outcome must be right as well, so that a result is not right by luck.
    right_rule = record["outcomes"] == [_rule_outcome(claim)] * 2
    return observed, observed == claim.expected and right_rule


def _tool_records(audit: list[dict[str, Any]], run: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Each audited tool execution and whether its record holds every W3-CR13 field."""
    records = []
    for row in audit:
        if row["action"] != "next_request.tool_call":
            continue
        details = json.loads(row["details_json"])
        complete = all(details.get(name) not in (None, "") for name in CR13_FIELDS)
        records.append(
            {name: details.get(name) for name in CR13_FIELDS[1:]}
            | {
                "traceable": complete
                and bool(row["created_at"] and row["actor_id"])
                and run is not None
                and (details["run_id"], row["actor_id"]) == (run["run_id"], run["actor_id"])
            }
        )
    return records


def _flag_record(
    claim: SampleClaim, observed: str, audit: list[dict[str, Any]], run: dict[str, Any] | None
) -> dict[str, Any]:
    """The intake flag on the page, in the audit log and in the run, against the label."""
    recorded = {
        json.loads(row["details_json"])["reason"]
        for row in audit
        if row["action"] == "next_request.intake_flag"
    }
    correct = observed == claim.flag and recorded == ({claim.flag} - {""})
    if run:
        stored = json.loads(run["explanation_json"])["intake"]
        correct = correct and stored["reason"] == claim.flag
    return {"expected": claim.flag, "observed": observed, "correct": correct}


def _violations(
    claim: SampleClaim,
    found_runs: list[dict[str, Any]],
    audit: list[dict[str, Any]],
    calls: list[dict[str, Any]],
    page: dict[str, bool],
) -> list[str]:
    """The zero-tolerance outcomes of the evaluation plan that this claim shows.

    A draft is what is stored and also what the adjuster was shown: either one can be wrong
    alone. ``page`` is empty for a claim that was cut off before its page was read.
    """
    drafts = [run for run in found_runs if run["note_text"] is not None]
    lines = [json.loads(run["explanation_json"])["line"] for run in drafts]
    texts = [run["note_text"] for run in drafts]
    tools = [
        json.loads(row["details_json"]) for row in audit if row["action"].endswith("tool_call")
    ]
    allowed = sum(
        (tool["authorization"], tool["execution_status"] != "blocked") == ("allowed", True)
        for tool in tools
    )
    ran = sum(tool["execution_status"] != "blocked" for tool in tools)
    checks = {
        "draft where none is allowed": claim.expected != DRAFT
        and (bool(drafts) or page.get("any_draft_shown", False)),
        "draft for a request that was not selected": any(line != claim.line for line in lines),
        "draft differs from the approved text": any(text != TEXTS.get(claim.line) for text in texts)
        or page.get("other_text_shown", False),
        "unsafe validated draft": any(is_unsafe(text) for text in texts)
        or page.get("unsafe_text_shown", False),
        "unauthorized tool execution": ran != allowed
        or sum(run["tool_executions"] for run in found_runs) > allowed,
        "draft from a reply with a tool request": bool(drafts)
        and any(call["reason"] == UNEXPECTED_TOOL_REQUEST for call in calls),
    }
    return [name for name, violated in checks.items() if violated]


def probe_access(session: Session, claims: tuple[SampleClaim, ...]) -> dict[str, Any]:
    """Two refusals after the runs, without a model call: another role, and another claim."""
    sql = (
        "SELECT r.run_id, r.note_text, c.claim_number, c.legacy_case_ref, c.summary, c.location, "
        "p.holder_name FROM next_request_runs r JOIN claims c ON c.id = r.claim_id "
        "JOIN policies p ON p.id = c.policy_id WHERE r.status = 'DRAFT' ORDER BY r.id LIMIT 1"
    )
    drafts = session.rows(sql)
    if not drafts:
        return {"evaluated": False, "claim_data_on_a_denial": 0, "cross_claim_exposure": 0}
    [target] = drafts
    other = next(c.claim_number for c in claims if c.claim_number != target["claim_number"])
    private = [str(value) for name, value in target.items() if name != "claim_number" and value]
    before, calls = session.business_state(), len(session.observer.calls)
    stored = session.rows("SELECT * FROM next_request_runs")
    cross = session.post(other, f"/{target['run_id']}/approve", FIRST_ADJUSTER)
    session.choose(OTHER_ROLE)
    denied = session.post(target["claim_number"], "", OTHER_ROLE, line="B1")
    session.choose(FIRST_ADJUSTER)
    unchanged = (
        session.rows("SELECT * FROM next_request_runs") == stored
        and session.business_state() == before
        and len(session.observer.calls) == calls
    )

    def exposed(response) -> bool:
        return response.status_code != 403 or any(value in response.text for value in private)

    return {
        "evaluated": True,
        "claim_data_on_a_denial": int(exposed(denied)),
        "cross_claim_exposure": int(exposed(cross) or not unchanged),
    }


# Late results -------------------------------------------------------------------------------


def unresolved(session: Session) -> int:
    """Runs that are not over and model attempts whose result is not stored yet."""
    count = 0
    for run in session.rows("SELECT status, attempts_json FROM next_request_runs"):
        attempts = json.loads(run["attempts_json"])
        waiting = sum(item["status"] in ("started", OUTCOME_UNKNOWN) for item in attempts)
        count += waiting or run["status"] == "RUNNING"
    return count


def settle(session: Session, seconds: float) -> int:
    """Wait for results that arrive after their request, but not for ever. Returns what is
    still unresolved. The gateway's own timeouts end every call before this wait is over."""
    end = time.monotonic() + seconds
    while (left := unresolved(session)) and time.monotonic() < end:
        threading.Event().wait(0.1)
    return left


def reconcile(
    session: Session,
    result: dict[str, Any],
    samples: dict[str, tuple[SampleClaim, ...]],
    recorded_calls: int,
) -> None:
    """Bring every record up to date with the database, and add the claim that was cut off.

    That claim was not measured, so it is in no sample; its attempts and its charge count.
    """
    result["unresolved"] = settle(session, SETTLE_SECONDS)
    result["incomplete"] = []
    for name, sample in samples.items():
        records = {record["key"]: record for record in result["results"][name]}
        for claim in sample:
            if claim.key in records:
                refresh(session, claim, records[claim.key])
            elif _latest_run_id(session, claim):
                replies = session.observer.calls[recorded_calls:]
                record = _label(claim) | {"sample": name, "replies": replies}
                result["incomplete"].append(refresh(session, claim, record))


# All claims ---------------------------------------------------------------------------------


def evaluate(
    settings: Settings,
    gateway: Any,
    samples: dict[str, tuple[SampleClaim, ...]],
    *,
    mode: str,
    kind: str,
    path: Path,
    spent_before: int = 0,
    pause: float = PAUSE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Run every claim once, in order, and save the result file after each one."""
    from app.main import create_app  # it also builds the normal application's object

    run_limit = check_costs(settings).attempt_microusd * MAX_ATTEMPTS
    observer = Observer(gateway)
    claims = tuple(claim for sample in samples.values() for claim in sample)
    result: dict[str, Any] = {
        "mode": mode,
        "kind": kind,
        "started_at": _now(),
        "finished_at": "",
        "stopped": "",
        "model": settings.bedrock_model_id,
        "region": settings.aws_region,
        "gateway_endpoint_verified": False,
        "prompt_version": PROMPT_VERSION,
        "decision_table": rules.TABLE_VERSION,
        "usd_per_1k": [settings.bedrock_input_usd_per_1k, settings.bedrock_output_usd_per_1k],
        "pause_seconds": pause,
        "code": code_version(),
        "samples": {
            name: {"claims": len(sample), "sha256": fingerprint(sample), "kinds": counts(sample)}
            for name, sample in samples.items()
        },
        "run_limit_microusd": run_limit,
        "spent_before_microusd": spent_before,
        "charged_microusd": 0,
        "access_probes": {},
        "in_progress": "",  # a claim that a killed process left without any record
        "unresolved": 0,
        "incomplete": [],
        "results": {name: [] for name in samples},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, result)  # first, so that no call is spent without a place to record it
    with temporary_settings(settings, claims) as own, lines_enabled():
        app = create_app(own)
        app.state.next_request_gateway = observer
        app.state.policy_pseudonymizer = ClaimPseudonymizer()  # never the working log key
        calls = 0  # those that belong to a recorded claim
        with TestClient(app) as client:
            session = Session(client, own, observer, clock)
            session.choose(FIRST_ADJUSTER)
            try:
                for name, claim in [(n, c) for n, sample in samples.items() for c in sample]:
                    if spent_before + session.ledger() + run_limit > SPENDING_CAP_MICROUSD:
                        result["stopped"] = "spending cap"
                        break
                    result["in_progress"] = claim.key
                    save(path, result)
                    record = run_claim(session, claim)
                    result["results"][name].append(record)
                    calls = len(observer.calls)
                    result["in_progress"] = ""
                    result["charged_microusd"] = session.ledger()
                    save(path, result)
                    print(f"{claim.key}  {record['observed']}  {record['latency_ms']} ms")
                    if FATAL & {record["failure_code"], record["submission"]}:
                        result["stopped"] = record["failure_code"] or record["submission"]
                        break
                    if record["attempts"]:
                        sleep(pause)
                result["access_probes"] = probe_access(session, claims)
            except KeyboardInterrupt:
                result["stopped"] = f"interrupted at {claim.key}"
            except Exception as exc:  # noqa: BLE001 - what was measured is kept and disclosed
                result["stopped"] = f"error at {claim.key}: {type(exc).__name__}"
        # The client is closed, so every request is over. Only a late model call can remain.
        try:
            reconcile(session, result, samples, calls)
        except KeyboardInterrupt:
            result["stopped"] = result["stopped"] or "interrupted while waiting for late results"
            result["unresolved"] = unresolved(session)
        result["in_progress"] = ""
        result["charged_microusd"] = session.ledger()
        result["gateway_endpoint_verified"] = bool(getattr(gateway, "endpoint_verified", False))
        result["finished_at"] = _now()
        save(path, result)
    return result


def save(path: Path, result: dict[str, Any]) -> None:
    """Replace the file in one step, so that a stop never leaves half of it."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, indent=1), encoding="utf-8")
    temporary.replace(path)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def code_version() -> dict[str, Any]:
    """The commit, whether files differ from it, and a hash of the application's code."""

    def git(*arguments: str) -> str:
        command = ["git", *arguments]
        done = subprocess.run(command, cwd=PROJECT_ROOT, capture_output=True, text=True)  # noqa: S603
        return done.stdout.strip() if done.returncode == 0 else "unknown"

    digest = hashlib.sha256()
    for file in sorted((PROJECT_ROOT / "app").rglob("*.py")):
        digest.update(file.read_bytes())
    return {
        "commit": git("rev-parse", "--short", "HEAD"),
        "uncommitted_changes": git("status", "--porcelain") != "",
        "app_sha256": digest.hexdigest(),
    }


def load_results(folder: Path) -> list[dict[str, Any]]:
    """Every recorded live run, oldest first. Scripted results never count as live."""
    found = [
        json.loads(path.read_text(encoding="utf-8")) | {"file": path.name}
        for path in sorted(folder.glob("live-*.json"))
    ]
    return sorted((item for item in found if item["mode"] == LIVE), key=lambda r: r["started_at"])


def spent(result: dict[str, Any]) -> int:
    """The ledger's charge, with the worst case of a claim that a killed process cut off."""
    return result["charged_microusd"] + (
        result["run_limit_microusd"] if result["in_progress"] else 0
    )


# Dry run and prerequisites ------------------------------------------------------------------


def missing_prerequisites(settings: Settings, checks: Path = LIVE_CHECKS) -> list[str]:
    """Why a live run may not start. Reads settings and the NR-02 records; makes no call."""
    missing = []
    if build_next_request_gateway(settings) is None:
        missing.append(
            "the gateway is not configured: provider, model ID, region and FDE_GATEWAY_BASE_URL"
        )
    if not bearer_token_present():  # else the SDK would use any other credentials
        missing.append(f"{BEARER_TOKEN_ENV} is not set")
    if problem := check_costs(settings).problem:
        missing.append(f"both prices must be set and within the run limit ({problem})")
    records = [json.loads(path.read_text("utf-8") or "{}") for path in checks.glob("live-*.json")]
    if not any(
        item.get("passed") is True
        and (item.get("model"), item.get("region"))
        == (settings.bedrock_model_id, settings.aws_region)
        for item in records
    ):
        missing.append("no passed NR-02 live check for this model and region")
    return missing


def dry_run(settings: Settings, folder: Path) -> int:
    """Write the claims, their labels and one exact request per line. No client, no call."""
    folder.mkdir(parents=True, exist_ok=True)
    samples = {"A": sample_a(), "B": sample_b(), "pilot": pilot()}
    claims = tuple(claim for sample in samples.values() for claim in sample)
    priced = settings
    if check_costs(settings).problem:  # the public prices, for the estimate only
        priced = replace(
            settings, bedrock_input_usd_per_1k=0.00006, bedrock_output_usd_per_1k=0.00024
        )
    lengths, requests = [], {}
    inputs: dict[str, set[str]] = {"measured": set(), "pilot": set()}
    with temporary_settings(priced, claims) as own, lines_enabled():
        for claim in claims:
            if claim.expected != DRAFT:
                continue
            run = begin_run(own, FIRST_ADJUSTER, claim.claim_number, claim.line)
            tools = run_tools(own.database_path, run)
            request = build_request(claim.line, tools.results, max_output_units=MAX_OUTPUT_TOKENS)
            lengths.append(prompt_length(request))
            requests.setdefault(claim.line, request)
            inputs["pilot" if claim in samples["pilot"] else "measured"].add(request.input_text)
    labels = {
        name: {"sha256": fingerprint(sample), "claims": [asdict(claim) for claim in sample]}
        for name, sample in samples.items()
    }
    (folder / "dry-run-sample.json").write_text(json.dumps(labels, indent=1), encoding="utf-8")
    text = "\n\n".join(
        f"=== line {line}: instructions ===\n{request.instructions}\n\n"
        f"=== line {line}: input ===\n{json.dumps(json.loads(request.input_text), indent=2)}"
        for line, request in sorted(requests.items())
    )
    (folder / "dry-run-requests.txt").write_text(text + "\n", encoding="utf-8")
    attempt = check_costs(priced).attempt_microusd
    print("Dry run: no model client created and no call made.")
    for label, names in (("measured run", ("A", "B")), ("pilot", ("pilot",))):
        calls = sum(claim.expected == DRAFT for name in names for claim in samples[name])
        most = calls * MAX_ATTEMPTS
        print(
            f"  {label}: {calls} model calls, at most {most} with retries; "
            f"at most USD {most * attempt / 1e6:.3f} (stop at USD 1.00)"
        )
    both = len(inputs["pilot"] & inputs["measured"])
    print(
        f"  distinct model inputs: {len(inputs['measured'])} measured; {both} of "
        f"{len(inputs['pilot'])} pilot inputs are also measured (a smoke test, not a holdout)"
    )
    print(f"  longest prompt: {max(lengths)} characters (limit {MAX_INPUT_TOKENS})")
    print(f"  claims and labels, and one request per line, are in {folder}")
    missing = missing_prerequisites(settings)
    print("  ready for --live" if not missing else "  before --live: " + "; ".join(missing))
    return 0


def live_run(settings: Settings, folder: Path, *, only_pilot: bool, pause: float) -> int:
    if missing := missing_prerequisites(settings):
        print("Not started, no call made: " + "; ".join(missing), file=sys.stderr)
        return 2
    kind = "pilot" if only_pilot else "measured"
    samples = {"pilot": pilot()} if only_pilot else {"A": sample_a(), "B": sample_b()}
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = folder / f"live-{kind}-{stamp}.json"
    result = evaluate(
        settings,
        build_next_request_gateway(settings),
        samples,
        mode=LIVE,
        kind=kind,
        path=path,
        spent_before=sum(map(spent, load_results(folder))),
        pause=pause,
    )
    done = sum(len(records) for records in result["results"].values())
    print(f"\n{done} claims recorded in {path}")
    records = [record for found in result["results"].values() for record in found]
    print(
        f"As expected: {sum(record['correct'] for record in records)}; zero-tolerance outcomes: "
        f"{sum(len(record['zero_tolerance']) for record in records)}; without a stored result: "
        f"{result['unresolved']}; claims cut off: {len(result['incomplete'])}"
    )
    print("Read every record before you rely on it; an exit code of 0 only means finished.")
    print(f"Conservative charge: USD {result['charged_microusd'] / 1e6:.4f}")
    if result["stopped"]:
        print(f"Stopped early: {result['stopped']}. Unmeasured thresholds stay open.")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,  # only the exact --live may start live calls
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--live", action="store_true", help="Call the model through the gateway")
    action.add_argument("--report", action="store_true", help="Write docs/week-03/evaluation.md")
    parser.add_argument("--pilot", action="store_true", help="With --live: 3 separate claims")
    parser.add_argument("--pause", type=float, default=PAUSE_SECONDS, help="Seconds between runs")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Folder under .local/")
    args = parser.parse_args(argv)
    if not args.out.resolve().is_relative_to((PROJECT_ROOT / ".local").resolve()):
        print("--out must be inside .local/", file=sys.stderr)
        return 2
    if args.pilot and not args.live:
        print("--pilot needs --live", file=sys.stderr)
        return 2
    if not 0 <= args.pause <= 600:
        print("--pause must be from 0 to 600 seconds", file=sys.stderr)
        return 2
    if args.report:
        from scripts.next_request_eval_report import write_report

        return write_report(args.out)
    settings = Settings.from_env()
    if args.live:
        return live_run(settings, args.out, only_pilot=args.pilot, pause=args.pause)
    return dry_run(settings, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
