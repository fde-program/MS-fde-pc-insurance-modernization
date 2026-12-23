"""Runs, cost ledger and retention for the next-request assistant (NR-05).

- ``next_request_runs``: one row per run, with why the request was offered and what each
  model attempt used. Drafts and reviews (NR-08, NR-09) are stored on the same row.
- ``next_request_cost_ledger``: one total per claim. An attempt is charged at its worst
  case before it starts and nothing is given back, so the total can only overstate spend.
- ``purge_expired``: deletes expired assistant data. It touches ``next_request_runs`` only.

No model is called here and no route uses this module yet (NR-08). The budget and the
retention periods are working assumptions (W3-WA5, W3-WA6), not approved requirements.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from contextlib import closing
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
    fingerprint,
)
from app.services.common import record_audit

# Limits (docs/week-03/architecture.md, section 5).
RUN_DEADLINE_SECONDS = 45
RUN_STALE_AFTER = timedelta(seconds=90)
MAX_ATTEMPTS = 2
MAX_INPUT_TOKENS = 6000  # a prompt has at most 6,000 characters, charged as as many tokens
MAX_OUTPUT_TOKENS = 200

# Money is counted in whole millionths of a US dollar, so sums are exact.
CLAIM_BUDGET_MICROUSD = 50_000  # USD 0.05 per claim, over the claim's life
RUN_LIMIT_MICROUSD = 10_000  # USD 0.01 for all attempts of one run

TEXT_RETENTION = timedelta(days=90)
RUN_RETENTION = timedelta(days=365)

RUNNING, NO_DRAFT, DRAFT = "RUNNING", "NO_DRAFT", "DRAFT"
DID_NOT_FINISH = "DID_NOT_FINISH"  # shown for an old RUNNING row, never stored

# Refusal reasons.
PRICES_NOT_SET = "prices_not_set"
PRICE_OVER_RUN_LIMIT = "price_over_run_limit"
RUN_IN_PROGRESS = "run_in_progress"
RUN_NOT_ACTIVE = "run_not_active"
ATTEMPT_LIMIT = "attempt_limit"
CLAIM_BUDGET_USED = "claim_budget_used"


class RunRefused(Exception):
    """A run or attempt that may not start. ``reason`` is one of the codes above."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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


@dataclass(frozen=True, slots=True)
class PurgeResult:
    texts: int  # runs whose draft text or rejection reason was cleared
    runs: int  # run rows deleted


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
    records read and the selection check (NR-08) belong to the same transaction. ``access``
    must come from ``authorize_claim`` in it, and the line from ``check_selection``, which
    holds the approval gate. An offered line also means that every evidence type and status
    is a known value, so the explanation holds no free text. The intake values come from
    ``read_intake_flag`` in the same transaction; a raised flag adds its own audit record.
    """
    if not access.allowed:
        raise PermissionError("A run needs an allowed access check.")
    if line_id not in assessment.offered:
        raise ValueError("A run needs a line that is offered on this claim.")
    # An unknown reason is an error here, before it can reach the permanent audit log.
    raised = IntakeReason(intake_reason) if intake_state == IntakeState.RAISED else None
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
        "observed_at": _stamp(now),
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
            _stamp(now),
            access.claim_id,
            _stamp(now - RUN_STALE_AFTER),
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
    )
    details = {"table_version": TABLE_VERSION, "line": line_id}
    audit_run(connection, run, "next_request.run_started", details)
    if raised:
        actions = (IntakeAction.DETAILS_WITHHELD, IntakeAction.CONFIRMATION_REQUIRED)
        audit_run(connection, run, INTAKE_AUDIT_ACTION, audit_details(raised, *actions))
    return run


def charge_attempt(database_path: Path, run: RunContext, *, now: datetime | None = None) -> int:
    """Charge the next attempt at its worst case, before it starts, and return its number.

    One short transaction: the charge and the attempt are stored together or not at all.
    A charge is never returned, also when the attempt fails or the process dies.
    """
    with transaction(database_path) as connection:
        attempts = _attempts_of_running(connection, run)
        if len(attempts) >= MAX_ATTEMPTS:
            raise RunRefused(ATTEMPT_LIMIT)
        connection.execute(
            """
            INSERT INTO next_request_cost_ledger(claim_id, updated_at) VALUES (?, ?)
            ON CONFLICT(claim_id) DO NOTHING
            """,
            (run.claim_id, _stamp(now)),
        )
        charged = connection.execute(
            """
            UPDATE next_request_cost_ledger
            SET charged_microusd = charged_microusd + ?, attempts = attempts + 1, updated_at = ?
            WHERE claim_id = ? AND charged_microusd + ? <= ?
            """,
            (
                run.attempt_microusd,
                _stamp(now),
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
    """Store what the attempt really used, for reporting. It never changes the ledger.

    A count the provider did not report, for example after a timeout, is stored as unknown
    (None), not as zero, and then the cost is unknown too. A reported zero stays zero.
    """
    units_in, units_out = result.reported_units
    known = units_in is not None and units_out is not None
    with transaction(database_path) as connection:
        attempts = _attempts_of_running(connection, run)
        if not 1 <= number <= len(attempts) or attempts[number - 1]["status"] != "started":
            raise ValueError("Only a charged attempt without a result can be recorded.")
        attempts[number - 1] |= {
            "status": result.fallback_reason or "ok",
            "latency_ms": latency_ms,
            "input_tokens": units_in,
            "output_tokens": units_out,
            "estimated_cost_usd": result.estimated_cost_usd if known else None,
        }
        _save_attempts(connection, run, attempts)


def finish_run(
    connection: sqlite3.Connection,
    run: RunContext,
    *,
    failure_code: str = "",
    tool_executions: int = 0,
    now: datetime | None = None,
) -> None:
    """End a run and write its audit record, in the caller's transaction.

    With a failure code the run ends ``NO_DRAFT``. Without one it ends ``DRAFT``: NR-08
    does that in its save transaction, after its own checks and with the note.
    """
    attempts = _attempts_of_running(connection, run)
    status = NO_DRAFT if failure_code else DRAFT
    started = run.deadline - RUN_DEADLINE_SECONDS
    latency_ms = round((time.monotonic() - started) * 1000)
    connection.execute(
        """
        UPDATE next_request_runs
        SET status = ?, failure_code = ?, tool_executions = ?, latency_ms = ?, finished_at = ?
        WHERE run_id = ?
        """,
        (status, failure_code or None, tool_executions, latency_ms, _stamp(now), run.run_id),
    )
    costs = [item.get("estimated_cost_usd") for item in attempts]
    known_cost = round(sum(cost for cost in costs if cost is not None), 10)
    details = {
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
    audit_run(connection, run, "next_request.run_finished", details)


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
    now = now or datetime.now(UTC)
    run = dict(row) | {"state": row["status"]}
    if row["status"] == RUNNING and row["started_at"] <= _stamp(now - RUN_STALE_AFTER):
        run["state"] = DID_NOT_FINISH
    if row["started_at"] <= _stamp(now - TEXT_RETENTION):
        run |= {"note_text": None, "phrase_ids_json": None, "rejection_reason": None}
    return run


def purge_expired(
    database_path: Path, *, now: datetime | None = None, dry_run: bool = False
) -> PurgeResult:
    """Delete run rows after one year, and draft texts and rejection reasons after 90 days.

    Periods count from the start of the run. Only ``next_request_runs`` is written: claims,
    evidence, audit records and the cost ledger stay. ``connect()`` sets ``secure_delete``,
    so the deleted content is overwritten in the database file.
    """
    if not Path(database_path).is_file():
        raise FileNotFoundError(database_path)  # connect() would create an empty database
    now = now or datetime.now(UTC)
    old_run = _stamp(now - RUN_RETENTION)
    old_text = _stamp(now - TEXT_RETENTION)
    has_text = (
        "started_at <= ? AND (note_text IS NOT NULL OR phrase_ids_json IS NOT NULL "
        "OR rejection_reason IS NOT NULL)"
    )
    if dry_run:
        with closing(connect(database_path)) as connection:
            runs, texts = connection.execute(
                "SELECT (SELECT COUNT(*) FROM next_request_runs WHERE started_at <= ?), "  # noqa: S608
                f"(SELECT COUNT(*) FROM next_request_runs WHERE started_at > ? AND {has_text})",
                (old_run, old_run, old_text),
            ).fetchone()
        return PurgeResult(texts=texts, runs=runs)
    with transaction(database_path) as connection:
        runs = connection.execute(
            "DELETE FROM next_request_runs WHERE started_at <= ?", (old_run,)
        ).rowcount
        texts = connection.execute(
            "UPDATE next_request_runs SET note_text = NULL, phrase_ids_json = NULL, "  # noqa: S608
            f"rejection_reason = NULL WHERE {has_text}",
            (old_text,),
        ).rowcount
    return PurgeResult(texts=texts, runs=runs)


def _stamp(now: datetime | None) -> str:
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
    connection.execute(
        "UPDATE next_request_runs SET attempts_json = ? WHERE run_id = ?",
        (json.dumps(attempts, sort_keys=True), run.run_id),
    )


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
