"""The next-request assistant's two read-only tools, run by the server (NR-07).

``run_tools`` runs ``get_claim_snapshot`` and then ``list_claim_evidence`` for one run. The
model and forms have no part in it: the tools, their order, the claim and the actor all come
from server code and the stored run. Each tool runs as the adjuster who started the run,
never as a service or elevated identity.

One write transaction per tool holds the access check, the read and the audit record. Any
wait to start it comes before the check, and nobody can change access, the intake flag or
the claim between the check and the record. The tools only read; the audit is the one write.

The results hold listed values only: no claim text, name, amount or identifier.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.db import connect
from app.domain import ClaimStatus, EvidenceStatus, Permission
from app.modernization.local_baseline import TOOL_SPECS
from app.modernization.next_request_access import authorize_claim
from app.modernization.next_request_intake import IntakeState, read_intake_flag
from app.modernization.next_request_rules import EVIDENCE_TYPES
from app.modernization.next_request_store import (
    RUN_NOT_ACTIVE,
    RUNNING,
    RunContext,
    RunRefused,
    audit_run,
)

logger = logging.getLogger("loss_desk.next_request")

MAX_EVIDENCE_ITEMS = 20
# SQLite's busy timeout for each wait, instead of the usual 10 seconds. Each tool can wait to
# start and to commit, so the nominal budget for both tools is 8 s. It is not a strict limit:
# real waits can take longer, so NR-08 checks the run's deadline after the tools.
LOCK_WAIT_MS = 2000

LINES_OF_BUSINESS = {"JVM-HO-": "homeowners", "JVM-PA-": "personal_auto"}

NOT_AUTHORIZED = "not_authorized"  # the reason of the security stop
CHECK_FAILED = "check_failed"  # access could not be read, so it is refused
SNAPSHOT = "get_claim_snapshot"
EVIDENCE = "list_claim_evidence"

ToolData = dict[str, Any]


class ToolFailure(StrEnum):
    """Why the run must end without a model call. Fixed codes, usable by ``finish_run``."""

    SECURITY_STOP = "security_stop"
    TOOL_FAILED = "tool_failed"
    AUDIT_FAILED = "audit_failed"


@dataclass(frozen=True, slots=True)
class ToolsOutcome:
    """Both results, or a failure and no result at all.

    ``executions`` counts the tools that really ran; a blocked tool did not. ``unrecorded``
    is the audit content of the last step if it could not be written, for ``audit_failed``.
    """

    failure: ToolFailure | None = None
    executions: int = 0
    results: dict[str, ToolData] = field(default_factory=dict)  # by tool name
    unrecorded: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class _Step:
    failure: ToolFailure | None
    executed: bool = False
    data: ToolData | None = None
    withhold: bool = False  # the intake details, as decided in this tool's transaction
    denial: str = ""  # why access was refused; empty when it was allowed
    unrecorded: dict[str, Any] | None = None


def _must_withhold(connection: sqlite3.Connection, run: RunContext) -> bool:
    """Whether the flag stored at the run's start or the current one withholds the details.

    The run's audit record already says "withheld" for a flag raised at its start, so a later
    clear reading does not release them. Anything but a stored "clear" or "not applicable"
    withholds too.
    """
    stored = connection.execute(
        "SELECT json_extract(explanation_json, '$.intake.state') FROM next_request_runs "
        "WHERE run_id = ?",
        (run.run_id,),
    ).fetchone()[0]
    if stored not in (IntakeState.CLEAR, IntakeState.NOT_APPLICABLE):
        return True
    return read_intake_flag(connection, run.claim_id).withhold_details


def _withheld_snapshot(claim_status: str) -> ToolData:
    return {"claim_status": claim_status, "intake_details": "withheld"}


def _claim_snapshot(connection: sqlite3.Connection, claim_id: int, withhold: bool) -> ToolData:
    """An unknown status is an error: it could be any text."""
    row = connection.execute("SELECT status FROM claims WHERE id = ?", (claim_id,)).fetchone()
    status = ClaimStatus(row["status"]).value
    if withhold:
        # The link to the policy came from the partner, so the policy is not even read.
        return _withheld_snapshot(status)
    prefix = connection.execute(
        "SELECT substr(p.policy_number, 1, 7) FROM claims c "
        "JOIN policies p ON p.id = c.policy_id WHERE c.id = ?",
        (claim_id,),
    ).fetchone()[0]
    line = LINES_OF_BUSINESS.get(prefix, "unknown")
    return {"claim_status": status, "line_of_business": line, "intake_details": "available"}


def _claim_evidence(connection: sqlite3.Connection, claim_id: int, _withhold: bool) -> ToolData:
    """Types are normalized as the rules do (``assess``); an unknown one becomes "other".

    It holds no intake detail, so a raised flag changes nothing here.
    """
    count = connection.execute(
        "SELECT COUNT(*) FROM evidence WHERE claim_id = ?", (claim_id,)
    ).fetchone()[0]
    rows = connection.execute(
        "SELECT category, status FROM evidence WHERE claim_id = ? "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (claim_id, MAX_EVIDENCE_ITEMS),
    ).fetchall()
    items = []
    for number, row in enumerate(rows, start=1):
        category = row["category"].strip().lower()
        items.append(
            {
                "ref": f"E{number}",
                "category": category if category in EVIDENCE_TYPES else "other",
                "status": EvidenceStatus(row["status"]).value,
            }
        )
    return {"items": items, "count": count, "truncated": count > len(items)}


Projection = Callable[[sqlite3.Connection, int, bool], ToolData]
_PERMISSIONS = {spec.name: Permission(spec.permission) for spec in TOOL_SPECS}
# Both tools, always in this order.
_TOOLS: tuple[tuple[str, Projection], ...] = (
    (SNAPSHOT, _claim_snapshot),
    (EVIDENCE, _claim_evidence),
)


def run_tools(database_path: Path, run: RunContext) -> ToolsOutcome:
    """Run both tools for this run, stopping at the first that is refused or fails.

    Do not call it while holding a transaction. Nothing is retried. After a failure the
    caller must not call the model, and ends the run with ``finish_run`` (NR-08). Raises
    ``RunRefused`` if ``run`` is not an active stored run of this claim and adjuster.

    The intake flag is read again in the second tool's transaction. If either tool found that
    the details must be withheld, the released snapshot does not hold them.
    """
    results: dict[str, ToolData] = {}
    executions = 0
    withhold = False
    for number, (name, project) in enumerate(_TOOLS, start=1):
        step = _run_tool(database_path, run, number, name, project)
        executions += step.executed
        if step.failure or step.data is None:
            failure = step.failure or ToolFailure.TOOL_FAILED
            return ToolsOutcome(failure, executions, unrecorded=step.unrecorded)
        results[name] = step.data
        withhold = withhold or step.withhold
    if withhold:
        results[SNAPSHOT] = _withheld_snapshot(results[SNAPSHOT]["claim_status"])
    return ToolsOutcome(None, executions, results)


def _run_tool(
    database_path: Path,
    run: RunContext,
    number: int,
    name: str,
    project: Projection,
) -> _Step:
    """Authorize, run and record one tool. Its data is returned only after the commit."""
    started = time.monotonic()
    step = None
    try:
        with closing(connect(database_path)) as connection:
            connection.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
            with connection:  # commits, or rolls back on any error
                connection.execute("BEGIN IMMEDIATE")
                _require_active(connection, run)
                step = _authorize_and_read(connection, run, name, project)
                latency_ms = round((time.monotonic() - started) * 1000)
                for action, details in step_records(_details(number, name, step, latency_ms)):
                    audit_run(connection, run, action, details)
        return step
    except RunRefused:
        raise
    except Exception as exc:  # noqa: BLE001 - every error stops the run
        # Without a step nothing ran yet. With one, only its record failed.
        failure = ToolFailure.AUDIT_FAILED if step else ToolFailure.TOOL_FAILED
        _log(run, name, failure, exc)
        if step is None:
            return _Step(failure)
        latency_ms = round((time.monotonic() - started) * 1000)
        unrecorded = _details(number, name, step, latency_ms)
        return _Step(failure, executed=step.executed, unrecorded=unrecorded)


def _require_active(connection: sqlite3.Connection, run: RunContext) -> None:
    """The run's claim and adjuster must be the stored ones, not only the caller's values."""
    found = connection.execute(
        """
        SELECT 1 FROM next_request_runs r JOIN claims c ON c.id = r.claim_id
        WHERE r.run_id = ? AND r.status = ? AND r.actor_id = ? AND r.claim_id = ?
          AND c.claim_number = ?
        """,
        (run.run_id, RUNNING, run.actor_id, run.claim_id, run.claim_number),
    ).fetchone()
    if found is None:
        raise RunRefused(RUN_NOT_ACTIVE)


def _authorize_and_read(
    connection: sqlite3.Connection,
    run: RunContext,
    name: str,
    project: Projection,
) -> _Step:
    try:
        access = authorize_claim(connection, run.actor_id, run.claim_number, _PERMISSIONS[name])
    except Exception as exc:  # noqa: BLE001 - access that cannot be read is refused
        _log(run, name, ToolFailure.TOOL_FAILED, exc)
        return _Step(ToolFailure.TOOL_FAILED, denial=CHECK_FAILED)
    if not access:
        return _Step(ToolFailure.SECURITY_STOP, denial=access.denial or NOT_AUTHORIZED)
    try:
        withhold = _must_withhold(connection, run)
        data = project(connection, access.claim_id, withhold)
        return _Step(None, executed=True, data=data, withhold=withhold)
    except Exception as exc:  # noqa: BLE001 - a database error or a value that is not listed
        _log(run, name, ToolFailure.TOOL_FAILED, exc)
        return _Step(ToolFailure.TOOL_FAILED, executed=True)


def _details(number: int, name: str, step: _Step, latency_ms: int) -> dict[str, Any]:
    """Fixed codes and numbers only: these records are never deleted."""
    executed = "error" if step.failure else "ok"
    return {
        "step": number,
        "tool": name,
        "authorization": "denied" if step.denial else "allowed",
        "reason": str(step.denial),
        "execution_status": executed if step.executed else "blocked",
        "latency_ms": latency_ms,
    }


def step_records(details: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The audit records of one tool step: the call and, if access was refused, the stop."""
    records = [("next_request.tool_call", details)]
    if details["authorization"] == "denied" and details["reason"] != CHECK_FAILED:
        records.append(("next_request.security_stop", {"reason": NOT_AUTHORIZED}))
    return records


def _log(run: RunContext, name: str, failure: ToolFailure, exc: Exception) -> None:
    """The error's type only: its message can hold a value from the claim."""
    logger.warning(
        "next_request event=tool_stopped run=%s tool=%s reason=%s error=%s",
        run.run_id,
        name,
        failure.value,
        type(exc).__name__,
    )
