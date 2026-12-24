"""Runs, cost ledger and retention for the next-request assistant (NR-05).

- ``next_request_runs``: one row per run, with why the request was offered and what each
  model attempt used. Drafts and reviews (NR-08, NR-09) are stored on the same row.
- ``next_request_cost_ledger``: one total per claim. An attempt is charged at its worst
  case before it starts and nothing is given back, so the total can only overstate spend.
- ``purge_expired``: deletes expired assistant data. It touches ``next_request_runs`` only.

No model is called here; ``next_request_draft`` (NR-08) runs the steps in order. The budget
and the retention periods are working assumptions (W3-WA5, W3-WA6), not approved requirements.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import connect, transaction
from app.modernization.contracts import ModelResult
from app.modernization.next_request_access import ClaimAccess
from app.modernization.next_request_intake import (
    INTAKE_AUDIT_ACTION,
    IntakeAction,
    IntakeReason,
    IntakeState,
    audit_details,
)
from app.modernization.next_request_rules import (
    LINES,
    TABLE_VERSION,
    Assessment,
    Audience,
    base_text,
    fingerprint,
)
from app.services.common import record_verified_audit as record_audit

# Limits (docs/week-03/architecture.md, section 5).
RUN_DEADLINE_SECONDS = 45
RUN_STALE_AFTER = timedelta(seconds=90)
MAX_ATTEMPTS = 2
MAX_INPUT_TOKENS = 6000  # a prompt has at most 6,000 characters, charged as as many tokens
MAX_OUTPUT_TOKENS = 200

MOST_WAIT_MS = 10_000  # for a lock, as everywhere in the application
_LOCK_STEP_MS = 100

# Money is counted in whole millionths of a US dollar, so sums are exact.
CLAIM_BUDGET_MICROUSD = 50_000  # USD 0.05 per claim, over the claim's life
RUN_LIMIT_MICROUSD = 10_000  # USD 0.01 for all attempts of one run

TEXT_RETENTION = timedelta(days=90)
RUN_RETENTION = timedelta(days=365)

RUNNING, NO_DRAFT, DRAFT = "RUNNING", "NO_DRAFT", "DRAFT"
APPROVED, REJECTED = "APPROVED", "REJECTED"  # the adjuster's review of a draft (NR-09)
SUPERSEDED = "SUPERSEDED"  # an open draft that a newer one replaced
DID_NOT_FINISH = "DID_NOT_FINISH"  # shown for an old RUNNING row, never stored

# Refusal reasons.
PRICES_NOT_SET = "prices_not_set"
PRICE_OVER_RUN_LIMIT = "price_over_run_limit"
RUN_IN_PROGRESS = "run_in_progress"
RUN_NOT_ACTIVE = "run_not_active"
ATTEMPT_LIMIT = "attempt_limit"
CLAIM_BUDGET_USED = "claim_budget_used"
DEADLINE = "deadline"
COOLDOWN = "cooldown"
STALE = "stale"  # the claim changed or has a newer run

UNRECORDED_TOOL = "unrecorded_tool"  # key in explanation_json, only after a failed tool record


class RunRefused(Exception):
    """A run, attempt or save that is not allowed. ``reason`` is a fixed code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class WriteNotStored(sqlite3.DatabaseError):
    """A change that SQLite did not make as written, although it reported no error."""


@dataclass(frozen=True, slots=True)
class CostCheck:
    """The worst case of one attempt, or why AI drafting is unavailable."""

    attempt_microusd: int = 0
    problem: str = ""


@dataclass(frozen=True, slots=True)
class RunContext:
    """What one run carries through one request. Built by the server, never from a form."""

    run_id: str
    claim_id: int
    claim_number: str
    actor_id: str
    line_id: str
    fingerprint: str
    deadline: float  # a time.monotonic() value
    attempt_microusd: int
    max_input_tokens: int = MAX_INPUT_TOKENS
    max_output_tokens: int = MAX_OUTPUT_TOKENS
    demo_lines: frozenset[str] | None = None  # Settings.demo_lines, checked again at each step


@dataclass(frozen=True, slots=True)
class PurgeResult:
    texts: int  # runs whose draft text or rejection reason was cleared
    runs: int  # run rows deleted
    held: int = 0  # expired run rows kept, because audit records are still missing


def check_costs(settings: Settings) -> CostCheck:
    """Price one attempt at its size caps. Checked at start-up and at every run start.

    A price of zero counts as not set: it would switch the claim budget off.
    """
    prices = (settings.bedrock_input_usd_per_1k, settings.bedrock_output_usd_per_1k)
    if any(price is None or not math.isfinite(price) or price <= 0 for price in prices):
        return CostCheck(problem=PRICES_NOT_SET)
    per_input, per_output = (Decimal(str(price)) for price in prices)
    usd = (per_input * MAX_INPUT_TOKENS + per_output * MAX_OUTPUT_TOKENS) / 1000
    microusd = int((usd * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
    if microusd * MAX_ATTEMPTS > RUN_LIMIT_MICROUSD:
        return CostCheck(problem=PRICE_OVER_RUN_LIMIT)
    return CostCheck(attempt_microusd=microusd)


def start_run(
    connection: sqlite3.Connection,
    settings: Settings,
    access: ClaimAccess,
    assessment: Assessment,
    line_id: str,
    *,
    prompt_version: str,
    intake_state: str = "",
    intake_reason: str = "",
    now: datetime | None = None,
) -> RunContext:
    """Insert the run and its audit record, or raise ``RunRefused`` with nothing written.

    ``connection`` is the caller's open ``transaction()``, so that the access check, the
    records read and the selection check belong to the same transaction. ``begin_run``
    (NR-08) is the only application code that calls this. ``access`` must come from
    ``authorize_claim`` in it, and the line from ``check_selection``, which holds the
    approval gate. An offered line also means that every evidence type and status is a known
    value, so the explanation holds no free text. The intake values come from
    ``read_intake_flag`` in the same transaction; a raised flag adds its own audit record.
    """
    if not access.allowed:
        raise PermissionError("A run needs an allowed access check.")
    if line_id not in assessment.offered:
        raise ValueError("A run needs a line that is offered on this claim.")
    # Any other value is an error here, before it can be stored or reach the audit log.
    if intake_state:
        IntakeState(intake_state)
    raised = IntakeReason(intake_reason) if intake_state == IntakeState.RAISED else None
    if intake_reason and not raised:
        raise ValueError("Only a raised intake flag has a reason.")
    costs = check_costs(settings)
    if costs.problem:
        raise RunRefused(costs.problem)
    now = now or datetime.now(UTC)
    claim = connection.execute(
        "SELECT claim_number FROM claims WHERE id = ?", (access.claim_id,)
    ).fetchone()
    fp = fingerprint(assessment, line_id, intake_state=intake_state, intake_reason=intake_reason)
    explanation = {
        "line": line_id,
        "table_version": TABLE_VERSION,
        "item_id": line_id,
        "audience": LINES[line_id].audience.value,
        "selected_by": "adjuster",
        "evidence": [
            {"ref": item.number, "category": item.type, "status": item.status}
            for item in assessment.evidence
        ],
        "coverage": assessment.coverage,
        "findings": [
            {
                "code": "awaiting_review",
                "ref": item.number,
                "owner": Audience.EVIDENCE_REVIEWER.value,
            }
            for item in assessment.awaiting_review
        ],
        "intake": {"state": intake_state, "reason": intake_reason},
        "observed_at": stamp(now),
        "prompt_version": prompt_version,
        "model": settings.bedrock_model_id,
        "fingerprint": fp,
    }
    run_id = uuid.uuid4().hex
    inserted = connection.execute(
        """
        INSERT INTO next_request_runs(
            run_id, claim_id, actor_id, status, explanation_json, fingerprint, started_at
        )
        SELECT ?, ?, ?, 'RUNNING', ?, ?, ?
        WHERE NOT EXISTS (
            SELECT 1 FROM next_request_runs
            WHERE claim_id = ? AND status = 'RUNNING' AND started_at > ?
        )
        """,
        (
            run_id,
            access.claim_id,
            access.actor.id,
            json.dumps(explanation, sort_keys=True),
            fp,
            stamp(now),
            access.claim_id,
            stamp(now - RUN_STALE_AFTER),
        ),
    ).rowcount
    if not inserted:
        raise RunRefused(RUN_IN_PROGRESS)
    run = RunContext(
        run_id=run_id,
        claim_id=access.claim_id,
        claim_number=claim["claim_number"],
        actor_id=access.actor.id,
        line_id=line_id,
        fingerprint=fp,
        deadline=time.monotonic() + RUN_DEADLINE_SECONDS,
        attempt_microusd=costs.attempt_microusd,
        demo_lines=settings.demo_lines,
    )
    details = {"table_version": TABLE_VERSION, "line": line_id}
    audit_run(connection, run, "next_request.run_started", details)
    if raised:
        actions = (IntakeAction.DETAILS_WITHHELD, IntakeAction.CONFIRMATION_REQUIRED)
        audit_run(connection, run, INTAKE_AUDIT_ACTION, audit_details(raised, *actions))
    return run


def claim_run(database_path: Path, run: RunContext) -> None:
    """Take a started run for work, once. Raises ``RunRefused`` if it was ever taken before.

    A run that was stopped, or whose process died, can therefore never go on, also when its
    end could not be stored. The mark is the latency, which only a run in work has.
    """
    with run_transaction(database_path, run.deadline) as connection:
        taken = connection.execute(
            "SELECT 1 FROM next_request_runs WHERE run_id = ? AND claim_id = ? AND actor_id = ? "
            "AND status = 'RUNNING' AND latency_ms IS NULL",
            (run.run_id, run.claim_id, run.actor_id),
        ).fetchone()
        if taken is None:
            raise RunRefused(RUN_NOT_ACTIVE)
        update_run(connection, run.run_id, run.claim_id, {"latency_ms": 0})


def require_cooldown(
    connection: sqlite3.Connection, access: ClaimAccess, seconds: float, now: datetime
) -> None:
    """Refuse a start too soon after this adjuster's last run on the claim.

    In the transaction that starts the run, so that it holds for simultaneous requests and
    for several server processes. A refused start stores no run and so uses no cooldown.
    """
    recent = connection.execute(
        "SELECT 1 FROM next_request_runs WHERE claim_id = ? AND actor_id = ? AND started_at > ?",
        (access.claim_id, access.actor.id, stamp(now - timedelta(seconds=seconds))),
    ).fetchone()
    if recent:
        raise RunRefused(COOLDOWN)


def charge_attempt(
    database_path: Path,
    run: RunContext,
    *,
    now: datetime | None = None,
    deadline: float | None = None,
) -> int:
    """Charge the next attempt at its worst case, before it starts, and return its number.

    One short transaction: the charge and the attempt are stored together or not at all.
    A charge is never returned, also when the attempt fails or the process dies.
    With ``deadline`` it waits for the database until then and no longer.
    """
    in_time = transaction(database_path)
    if deadline is not None:
        in_time = run_transaction(database_path, deadline)
    with in_time as connection:
        attempts = _attempts_of_running(connection, run)
        if len(attempts) >= MAX_ATTEMPTS:
            raise RunRefused(ATTEMPT_LIMIT)
        connection.execute(
            """
            INSERT INTO next_request_cost_ledger(claim_id, updated_at) VALUES (?, ?)
            ON CONFLICT(claim_id) DO NOTHING
            """,
            (run.claim_id, stamp(now)),
        )
        charged = connection.execute(
            """
            UPDATE next_request_cost_ledger
            SET charged_microusd = charged_microusd + ?, attempts = attempts + 1, updated_at = ?
            WHERE claim_id = ? AND charged_microusd + ? <= ?
            """,
            (
                run.attempt_microusd,
                stamp(now),
                run.claim_id,
                run.attempt_microusd,
                CLAIM_BUDGET_MICROUSD,
            ),
        ).rowcount
        if not charged:
            raise RunRefused(CLAIM_BUDGET_USED)
        number = len(attempts) + 1
        attempts.append(
            {"attempt": number, "status": "started", "charged_microusd": run.attempt_microusd}
        )
        _save_attempts(connection, run, attempts)
    return number


def record_attempt(
    database_path: Path, run: RunContext, number: int, result: ModelResult, latency_ms: int
) -> None:
    """``save_attempt`` in its own transaction."""
    with transaction(database_path) as connection:
        save_attempt(connection, run, number, result, latency_ms)


def save_attempt(
    connection: sqlite3.Connection,
    run: RunContext,
    number: int,
    result: ModelResult,
    latency_ms: int | None,
) -> dict[str, Any]:
    """Store what the attempt really used, for reporting. It never changes the ledger.

    In the caller's transaction, so that its audit records are stored with it or not at all.
    A count the provider did not report, for example after a timeout, is stored as unknown
    (None), not as zero, and then the cost is unknown too. A reported zero stays zero.
    Returns the stored values, which hold codes and numbers only.
    """
    attempts = _attempts_of_running(connection, run)
    if not 1 <= number <= len(attempts) or attempts[number - 1]["status"] != "started":
        raise ValueError("Only a charged attempt without a result can be recorded.")
    used = attempt_use(result, latency_ms)
    attempts[number - 1] |= used
    _save_attempts(connection, run, attempts)
    return used


def attempt_use(result: ModelResult, latency_ms: int | None) -> dict[str, Any]:
    """An attempt's outcome and use: codes and numbers only."""
    units_in, units_out = result.reported_units
    known = units_in is not None and units_out is not None
    return {
        "status": result.fallback_reason or "ok",
        "latency_ms": latency_ms,
        "input_tokens": units_in,
        "output_tokens": units_out,
        "estimated_cost_usd": result.estimated_cost_usd if known else None,
    }


def save_draft(
    connection: sqlite3.Connection,
    run: RunContext,
    *,
    phrase_ids: Sequence[str],
    note: str,
    tool_executions: int,
    now: datetime | None = None,
) -> None:
    """Store the note and end the run as ``DRAFT``, replacing an older open draft.

    ``connection`` is the caller's open ``transaction()``, in which the caller has checked
    access and the claim's facts again. Raises ``RunRefused`` if the run is over, past its
    deadline or no longer the claim's newest; the caller must then roll back. The clock is
    read here, after any wait for the lock.
    """
    if note != base_text(run.line_id):
        raise ValueError("Only the approved text of the run's line can be saved.")
    _attempts_of_running(connection, run)
    newest = connection.execute(
        "SELECT run_id FROM next_request_runs WHERE claim_id = ? ORDER BY id DESC LIMIT 1",
        (run.claim_id,),
    ).fetchone()
    if newest["run_id"] != run.run_id:
        raise RunRefused(STALE)
    if time.monotonic() >= run.deadline:
        raise RunRefused(DEADLINE)
    connection.execute(
        "UPDATE next_request_runs SET status = ? WHERE claim_id = ? AND status = ?",
        (SUPERSEDED, run.claim_id, DRAFT),
    )
    if connection.execute(
        "SELECT 1 FROM next_request_runs WHERE claim_id = ? AND status = ?", (run.claim_id, DRAFT)
    ).fetchone():
        raise WriteNotStored("The older draft was not replaced.")
    text = {"phrase_ids_json": json.dumps(list(phrase_ids)), "note_text": note}
    finish_run(connection, run, tool_executions=tool_executions, now=now, text=text)


def save_unrecorded_tool(
    connection: sqlite3.Connection, run: RunContext, details: dict[str, Any]
) -> None:
    """Keep the audit content of a tool step that could not be recorded, on the running run.

    It is stored beside the explanation, so that ``recover_audit`` can write what happened.
    """
    row = connection.execute(
        "SELECT explanation_json FROM next_request_runs "
        "WHERE run_id = ? AND claim_id = ? AND status = 'RUNNING'",
        (run.run_id, run.claim_id),
    ).fetchone()
    if row is None:
        raise RunRefused(RUN_NOT_ACTIVE)
    explanation = json.loads(row["explanation_json"]) | {UNRECORDED_TOOL: details}
    values = {"explanation_json": json.dumps(explanation, sort_keys=True)}
    update_run(connection, run.run_id, run.claim_id, values)


def finish_run(
    connection: sqlite3.Connection,
    run: RunContext,
    *,
    failure_code: str = "",
    tool_executions: int = 0,
    now: datetime | None = None,
    latency_ms: int | None = None,
    text: dict[str, str] | None = None,
    audit: bool = True,
    written_later: bool = False,
) -> None:
    """End a run and write its audit record, in the caller's transaction.

    With a failure code the run ends ``NO_DRAFT``. Without one it ends ``DRAFT``: use
    ``save_draft`` for that, which gives the note as ``text`` and checks the run first.
    ``audit=False`` is only for a run without a draft whose record cannot be written now;
    ``recover_audit`` writes it later.

    ``now`` and ``latency_ms`` say when the run was over, if that was before this call. With
    ``written_later`` the audit record names that time, because its own is the time of writing.
    """
    if not (audit or failure_code):
        raise ValueError("A draft needs its audit record.")
    attempts = _attempts_of_running(connection, run)
    status = NO_DRAFT if failure_code else DRAFT
    if latency_ms is None:
        started = run.deadline - RUN_DEADLINE_SECONDS
        latency_ms = round((time.monotonic() - started) * 1000)
    values = {
        "status": status,
        "failure_code": failure_code or None,
        "tool_executions": tool_executions,
        "latency_ms": latency_ms,
        "finished_at": stamp(now),
    }
    update_run(connection, run.run_id, run.claim_id, values | (text or {}))
    if audit:
        details = finished_details(status, failure_code, attempts, tool_executions, latency_ms)
        if written_later:
            details["occurred_at"] = values["finished_at"]
        audit_run(connection, run, "next_request.run_finished", details)


def finished_details(
    status: str,
    failure_code: str,
    attempts: list[dict[str, Any]],
    tool_executions: int,
    latency_ms: int | None,
) -> dict[str, Any]:
    """The content of a run's last audit record, from what its row holds."""
    costs = [item.get("estimated_cost_usd") for item in attempts]
    known_cost = round(sum(cost for cost in costs if cost is not None), 10)
    return {
        "outcome": status,
        "failure_code": failure_code,
        "model_attempts": len(attempts),
        "tool_executions": tool_executions,
        "latency_ms": latency_ms,
        # The total only when every attempt's cost is known; otherwise what is known so far.
        "estimated_cost_usd": None if None in costs else known_cost,
        "known_cost_usd": known_cost,
        "attempts_with_unknown_cost": costs.count(None),
    }


def latest_run(
    connection: sqlite3.Connection, claim_id: int, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """The claim's newest run with a ``state`` to show. The caller has checked access.

    Text past its period is left out even if the cleanup has not run yet. That is a second
    line of defence, not the cleanup.
    """
    row = connection.execute(
        "SELECT * FROM next_request_runs WHERE claim_id = ? ORDER BY id DESC LIMIT 1", (claim_id,)
    ).fetchone()
    if row is None:
        return None
    return _to_show(row, now or datetime.now(UTC))


def runs_to_show(
    connection: sqlite3.Connection, claim_id: int, *, limit: int, now: datetime | None = None
) -> list[dict[str, Any]]:
    """The claim's newest run and its runs that gave a draft, newest first (NR-09).

    As ``latest_run``, with the names of the adjuster who started and who reviewed each run.
    """
    now = now or datetime.now(UTC)
    rows = connection.execute(
        """
        SELECT r.*, starter.name AS started_by_name, reviewer.name AS reviewed_by_name
        FROM next_request_runs r
        JOIN actors starter ON starter.id = r.actor_id
        LEFT JOIN actors reviewer ON reviewer.id = r.reviewed_by
        WHERE r.claim_id = ? AND (
            r.status IN (?, ?, ?, ?)
            OR r.id = (SELECT MAX(id) FROM next_request_runs WHERE claim_id = ?)
        )
        ORDER BY r.id DESC LIMIT ?
        """,
        (claim_id, DRAFT, APPROVED, REJECTED, SUPERSEDED, claim_id, limit),
    ).fetchall()
    return [_to_show(row, now) for row in rows]


def _to_show(row: sqlite3.Row, now: datetime) -> dict[str, Any]:
    run = dict(row) | {"state": row["status"]}
    if row["status"] == RUNNING and row["started_at"] <= stamp(now - RUN_STALE_AFTER):
        run["state"] = DID_NOT_FINISH
    if row["started_at"] <= stamp(now - TEXT_RETENTION):
        run |= {"note_text": None, "phrase_ids_json": None, "rejection_reason": None}
    return run


def purge_expired(
    database_path: Path,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    held: Sequence[str] = (),
    keep_rows: bool = False,
) -> PurgeResult:
    """Delete run rows after one year, and draft texts and rejection reasons after 90 days.

    Periods count from the start of the run. Only ``next_request_runs`` is written: claims,
    evidence, audit records and the cost ledger stay. ``connect()`` sets ``secure_delete``,
    so the deleted content is overwritten in the database file.

    ``held`` are the run IDs whose rows ``recover_audit`` still needs: their texts are cleared
    but the rows stay. ``keep_rows`` does that for every run, when these IDs are not known.
    """
    if not Path(database_path).is_file():
        raise FileNotFoundError(database_path)  # connect() would create an empty database
    now = now or datetime.now(UTC)
    old_run = stamp(now - RUN_RETENTION)
    old_text = stamp(now - TEXT_RETENTION)
    has_text = (
        "started_at <= ? AND (note_text IS NOT NULL OR phrase_ids_json IS NOT NULL "
        "OR rejection_reason IS NOT NULL)"
    )
    free = "started_at <= ? AND NOT (? OR run_id IN (SELECT value FROM json_each(?)))"
    which = (old_run, keep_rows, json.dumps(list(held)))
    if dry_run:
        with closing(connect(database_path)) as connection:
            expired, runs, texts = connection.execute(
                "SELECT (SELECT COUNT(*) FROM next_request_runs WHERE started_at <= ?), "  # noqa: S608
                f"(SELECT COUNT(*) FROM next_request_runs WHERE {free}), "
                f"(SELECT COUNT(*) FROM next_request_runs WHERE NOT ({free}) AND {has_text})",
                (old_run, *which, *which, old_text),
            ).fetchone()
        return PurgeResult(texts=texts, runs=runs, held=expired - runs)
    with transaction(database_path) as connection:
        runs = connection.execute(
            f"DELETE FROM next_request_runs WHERE {free}",  # noqa: S608
            which,
        ).rowcount
        left = connection.execute(
            "SELECT COUNT(*) FROM next_request_runs WHERE started_at <= ?", (old_run,)
        ).fetchone()[0]
        texts = connection.execute(
            "UPDATE next_request_runs SET note_text = NULL, phrase_ids_json = NULL, "  # noqa: S608
            f"rejection_reason = NULL WHERE {has_text}",
            (old_text,),
        ).rowcount
    return PurgeResult(texts=texts, runs=runs, held=left)


def begin_within(
    connection: sqlite3.Connection, deadline: float | None, most_ms: int, *, write: bool = True
) -> None:
    """Begin a transaction, waiting for a lock until the deadline and at most ``most_ms``.

    After the deadline it does not wait at all, but a free database can still be used. A write
    is exclusive: an ordinary one waits a second time, for readers, at its commit. SQLite adds
    up the pauses it asked for, not the time that passed, so it waits in short steps here and
    the clock decides. Raises ``sqlite3.OperationalError`` when the lock is not free in time.
    """
    until = time.monotonic() + most_ms / 1000
    until = until if deadline is None else min(until, deadline)
    if not write:
        connection.execute("BEGIN")  # one snapshot, from the first read on
    statement = "BEGIN EXCLUSIVE" if write else "SELECT COUNT(*) FROM sqlite_master"
    for _ in range(most_ms // _LOCK_STEP_MS + 1):
        left_ms = int((until - time.monotonic()) * 1000)
        connection.execute(f"PRAGMA busy_timeout = {max(0, min(_LOCK_STEP_MS, left_ms))}")
        try:
            connection.execute(statement).fetchone()
            return
        except sqlite3.OperationalError as exc:
            if not is_locked(exc) or time.monotonic() >= until:
                raise
    raise sqlite3.OperationalError("database is locked")


@contextmanager
def run_transaction(database_path: Path, deadline: float) -> Iterator[sqlite3.Connection]:
    """A write transaction of a run. Its one wait, at its start, ends at the deadline."""
    with closing(connect(database_path)) as connection:
        begin_within(connection, deadline, MOST_WAIT_MS)
        with connection:  # commits, or rolls back on any error
            yield connection


def is_locked(exc: sqlite3.OperationalError) -> bool:
    return getattr(exc, "sqlite_errorcode", sqlite3.SQLITE_BUSY) & 0xFF == sqlite3.SQLITE_BUSY


def stamp(now: datetime | None) -> str:
    """UTC with milliseconds. The width is fixed, so stored times compare as text."""
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("Times must carry a time zone.")
    return now.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _attempts_of_running(connection: sqlite3.Connection, run: RunContext) -> list[dict[str, Any]]:
    row = connection.execute(
        "SELECT attempts_json FROM next_request_runs "
        "WHERE run_id = ? AND claim_id = ? AND status = 'RUNNING'",
        (run.run_id, run.claim_id),
    ).fetchone()
    if row is None:
        raise RunRefused(RUN_NOT_ACTIVE)
    return json.loads(row["attempts_json"])


def _save_attempts(
    connection: sqlite3.Connection, run: RunContext, attempts: list[dict[str, Any]]
) -> None:
    values = {"attempts_json": json.dumps(attempts, sort_keys=True)}
    update_run(connection, run.run_id, run.claim_id, values)


def update_run(
    connection: sqlite3.Connection,
    run_id: str,
    claim_id: int,
    values: dict[str, Any],
    *,
    status: str = RUNNING,
) -> None:
    """Change one row in this status and read it back. ``values`` has fixed column names.

    Raises ``WriteNotStored`` if the row does not hold exactly these values afterwards; the
    caller must then roll back.
    """
    changed = connection.execute(
        f"UPDATE next_request_runs SET {', '.join(f'{name} = ?' for name in values)} "  # noqa: S608
        "WHERE run_id = ? AND claim_id = ? AND status = ?",
        (*values.values(), run_id, claim_id, status),
    ).rowcount
    stored = connection.execute(
        f"SELECT {', '.join(values)} FROM next_request_runs WHERE run_id = ?",  # noqa: S608
        (run_id,),
    ).fetchone()
    if changed != 1 or stored is None or tuple(stored) != tuple(values.values()):
        raise WriteNotStored("The run was not stored as written.")


def audit_run(
    connection: sqlite3.Connection, run: RunContext, action: str, details: dict[str, Any]
) -> None:
    """A business audit record of this run: fixed codes and numbers only, never free text."""
    record_audit(
        connection,
        actor_id=run.actor_id,
        action=action,
        entity_type="claim",
        entity_id=run.claim_number,
        details={"run_id": run.run_id, "claim_number": run.claim_number, **details},
    )
