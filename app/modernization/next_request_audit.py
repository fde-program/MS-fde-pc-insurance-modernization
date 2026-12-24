"""The audit trail of a draft run: complete before a draft, completed later after a failure (NR-08).

The run row says how a run ended and what each model attempt used. If an audit record could not
be written, the run still ends without a draft and ``recover_audit`` writes the missing records
from that row: right after the run, before the claim's next run, at every start of the
application and before the daily cleanup. A record is never invented: only what the row says is
recorded. No tool and no model call is ever run again.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.db import connect
from app.modernization.bedrock import UNEXPECTED_TOOL_REQUEST
from app.modernization.contracts import ModelResult
from app.modernization.next_request_store import (
    NO_DRAFT,
    RUN_NOT_ACTIVE,
    RUN_STALE_AFTER,
    RUNNING,
    UNRECORDED_TOOL,
    RunContext,
    RunRefused,
    attempt_use,
    audit_run,
    begin_within,
    finished_details,
    stamp,
    update_run,
)
from app.modernization.next_request_tools import EVIDENCE, SNAPSHOT, ToolFailure, step_records
from app.services.common import record_verified_audit

logger = logging.getLogger("loss_desk.next_request")

RUN_STARTED = "next_request.run_started"
TOOL_CALL = "next_request.tool_call"
MODEL_CALL = "next_request.model_call"
SECURITY_STOP = "next_request.security_stop"
RUN_FINISHED = "next_request.run_finished"

TOOL_STEPS = {1: SNAPSHOT, 2: EVIDENCE}
MODEL_STEP = 3  # after the two tools
LOCK_WAIT_MS = 2000  # the longest wait of a recovery for a lock

# The status of an attempt that was charged and then not made, because a check after the
# charge stopped it. It used nothing, so its real cost is known to be zero.
NOT_SENT = "not_sent"
# An attempt without a result: its process ended, or the run's deadline came first.
OUTCOME_UNKNOWN = "outcome_unknown"
DID_NOT_FINISH = "did_not_finish"  # the failure code of a run whose process ended
_NO_CALL = ("started", NOT_SENT)
_UNREADABLE = (ValueError, TypeError, KeyError, AttributeError)  # a row that holds other content

Record = tuple[str, dict[str, Any]]  # action and details


@dataclass(frozen=True, slots=True)
class Recovery:
    closed: int = 0  # abandoned runs that were ended
    written: int = 0  # audit records written now
    pending: int = 0  # runs and records that still could not be written


def log_recovery(result: Recovery) -> None:
    """Numbers only, and nothing when there was nothing to do."""
    if result != Recovery():
        logger.warning(
            "next_request event=audit_recovery closed=%s written=%s pending=%s",
            result.closed,
            result.written,
            result.pending,
        )


def blocked_call_details(latency_ms: int | None) -> dict[str, Any]:
    """The security record of an unexpected tool request: never a tool name or arguments."""
    return {
        "reason": UNEXPECTED_TOOL_REQUEST,
        "tool": "unregistered",  # no tool is offered, so any name is
        "authorization": "denied",
        "execution_status": "blocked",
        "latency_ms": latency_ms,
    }


def abandoned_end(attempts_json: str, records: list[Record]) -> dict[str, Any]:
    """How an abandoned run ended, from its stored attempts and its audit records.

    The recovery stores these values. Until then the panel shows them (NR-09), because the
    row of an unfinished run holds no tool count and only a mark as its latency.
    """
    attempts = json.loads(attempts_json)
    for item in attempts:
        if item["status"] == "started":
            item["status"] = OUTCOME_UNKNOWN
            item |= dict.fromkeys(
                ("latency_ms", "input_tokens", "output_tokens", "estimated_cost_usd")
            )
    stopped = any(action == SECURITY_STOP for action, _ in records) or any(
        item["status"] == UNEXPECTED_TOOL_REQUEST for item in attempts
    )
    executions = sum(
        action == TOOL_CALL and details.get("execution_status") != "blocked"
        for action, details in records
    )
    return {
        "failure_code": ToolFailure.SECURITY_STOP.value if stopped else DID_NOT_FINISH,
        "attempts_json": json.dumps(attempts, sort_keys=True),
        "tool_executions": executions,
        "latency_ms": None,  # unknown
    }


def is_complete(connection: sqlite3.Connection, run: RunContext) -> bool:
    """Whether every step before the save has its record: the condition for a draft."""
    row = _read_run(connection, run.run_id)
    records = _records(connection, run_id=run.run_id).get(run.run_id, [])
    found = {
        action: [details for name, details in records if name == action]
        for action in (RUN_STARTED, TOOL_CALL, MODEL_CALL, SECURITY_STOP, RUN_FINISHED)
    }
    tools = [
        (item.get("step"), item.get("tool"), item.get("authorization"), item["execution_status"])
        for item in found[TOOL_CALL]
    ]
    calls = [(item.get("attempt"), item.get("status")) for item in found[MODEL_CALL]]
    sent = [
        (item["attempt"], item["status"])
        for item in json.loads(row["attempts_json"])
        if item["status"] != NOT_SENT
    ]
    return (
        len(found[RUN_STARTED]) == 1
        and tools == [(step, name, "allowed", "ok") for step, name in TOOL_STEPS.items()]
        and calls == sent
        and [status for _, status in calls][-1:] == ["ok"]
        and not found[SECURITY_STOP]
        and not found[RUN_FINISHED]
    )


def recover_audit(
    database_path: Path,
    *,
    claim_number: str = "",
    run_id: str = "",
    now: datetime | None = None,
    deadline: float | None = None,
) -> Recovery:
    """End abandoned runs and write missing audit records, for all runs, one claim or one run.

    A RUNNING row older than 90 s has no working process any more: the run's deadline is 45 s
    and a later save is refused. Each record has its own transaction, so one that cannot be
    written does not hold back the others. Repeating it, also at the same time, writes nothing
    twice. Do not call it while holding a transaction.

    It waits once for a lock, at most until ``deadline`` (a ``time.monotonic()`` value), and
    then counts the rest as pending.
    """
    if not Path(database_path).is_file():
        raise FileNotFoundError(database_path)  # connect() would create an empty database
    cutoff = _abandoned_before(now)
    with _read(database_path, deadline) as connection:
        found = _unfinished(connection, cutoff, claim_number=claim_number, run_id=run_id)
    closed = written = pending = 0
    locked = False
    for row, missing in found:
        try:
            if not locked and row["status"] == RUNNING:
                closed += _close(database_path, row["run_id"], cutoff, now, deadline)
            if not locked:
                done, left, locked = _write_missing(database_path, row["run_id"], deadline)
                written += done
                pending += left
                continue
        except sqlite3.OperationalError:
            locked = True
        except (sqlite3.Error, *_UNREADABLE):
            pass
        pending += max(1, len(missing))
    return Recovery(closed, written, pending)


def purge_limits(database_path: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """What ``purge_expired`` must not delete: only the runs that still need a recovery.

    Read on its own, so it also holds after a recovery that failed. If not even that can be
    read, every run row is kept; expired texts are cleared in any case.
    """
    try:
        if not Path(database_path).is_file():
            raise FileNotFoundError(database_path)  # connect() would create an empty database
        with _read(database_path, None) as connection:
            found = _unfinished(connection, _abandoned_before(now))
    except Exception as exc:  # noqa: BLE001 - deleting less is the safe side
        logger.warning("next_request event=audit_check_failed error=%s", type(exc).__name__)
        return {"keep_rows": True}
    held = [row["run_id"] for row, _ in found]
    return {"held": held} if held else {}


def record_missing(connection: sqlite3.Connection, run: RunContext) -> None:
    """Write what the closed run lacks, in the caller's transaction."""
    for action, details in _missing_now(connection, run.run_id):
        audit_run(connection, run, action, details)


def amend_closed_run(
    connection: sqlite3.Connection,
    run: RunContext,
    *,
    attempt: tuple[int, ModelResult, int | None] | None,
    unrecorded_tool: dict[str, Any] | None = None,
    failure_code: str = "",
    tool_executions: int = 0,
    ended: tuple[datetime, int] | None = None,
) -> None:
    """Store what a closed run did after all. The run stays over and never has a draft.

    Only for a run without a draft, and only for an attempt whose outcome is unknown;
    otherwise ``RunRefused``. The row then holds the effective result. Records already written
    stay, and ``record_missing`` or ``recover_audit`` adds newer ones marked ``late``: the
    newest record of an attempt and of the run's end is the one that counts. ``ended`` is the
    request's own time and latency, if it could not store them itself. A run that the recovery
    closed takes them also on their own, with the request's failure code instead of
    ``did_not_finish``. A security stop stays one.
    """
    row = _read_run(connection, run.run_id)
    if row is None or row["claim_id"] != run.claim_id or row["status"] != NO_DRAFT:
        raise RunRefused(RUN_NOT_ACTIVE)
    values: dict[str, Any] = {}
    if attempt is not None:
        number, result, latency_ms = attempt
        attempts = json.loads(row["attempts_json"])
        if not 1 <= number <= len(attempts) or attempts[number - 1]["status"] != OUTCOME_UNKNOWN:
            raise RunRefused(RUN_NOT_ACTIVE)
        attempts[number - 1] |= attempt_use(result, latency_ms)
        values["attempts_json"] = json.dumps(attempts, sort_keys=True)
    if unrecorded_tool is not None:
        if row["failure_code"] != DID_NOT_FINISH:
            raise RunRefused(RUN_NOT_ACTIVE)
        explanation = json.loads(row["explanation_json"]) | {UNRECORDED_TOOL: unrecorded_tool}
        values["explanation_json"] = json.dumps(explanation, sort_keys=True)
        values["tool_executions"] = tool_executions
    if ended and row["latency_ms"] is None:  # closed by the recovery, which cannot know it
        values |= {"finished_at": stamp(ended[0]), "latency_ms": ended[1]}
    if not values:
        raise RunRefused(RUN_NOT_ACTIVE)
    provisional = row["failure_code"] == DID_NOT_FINISH
    lasting = failure_code in (ToolFailure.AUDIT_FAILED, ToolFailure.SECURITY_STOP)
    stopped = row["failure_code"] == ToolFailure.SECURITY_STOP
    if failure_code and (provisional or (lasting and not stopped)):
        values["failure_code"] = failure_code
    update_run(connection, run.run_id, run.claim_id, values, status=NO_DRAFT)


_SELECT_RUN = (
    "SELECT r.*, c.claim_number FROM next_request_runs r JOIN claims c ON c.id = r.claim_id"
)


def _read_run(connection: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
    return connection.execute(f"{_SELECT_RUN} WHERE r.run_id = ?", (run_id,)).fetchone()


def _abandoned_before(now: datetime | None) -> str:
    return stamp((now or datetime.now(UTC)) - RUN_STALE_AFTER)


def _unfinished(
    connection: sqlite3.Connection, cutoff: str, *, claim_number: str = "", run_id: str = ""
) -> list[tuple[sqlite3.Row, list[Record]]]:
    """Abandoned runs and ended runs without all their records, oldest first.

    A row that cannot be read is among them, so that it is neither skipped nor deleted.
    """
    rows = connection.execute(
        f"{_SELECT_RUN} WHERE (r.status = ? OR (r.status = ? AND r.started_at <= ?)) "  # noqa: S608
        "AND ? IN ('', c.claim_number) AND ? IN ('', r.run_id) ORDER BY r.id",
        (NO_DRAFT, RUNNING, cutoff, claim_number, run_id),
    ).fetchall()
    records = _records(connection, claim_number=claim_number, run_id=run_id) if rows else {}
    found = []
    for row in rows:
        try:
            missing = _missing(row, records.get(row["run_id"], []))
        except _UNREADABLE:
            missing = []
        else:
            if row["status"] == NO_DRAFT and not missing:
                continue
        found.append((row, missing))
    return found


def _records(
    connection: sqlite3.Connection, *, claim_number: str = "", run_id: str = ""
) -> dict[str, list[Record]]:
    """The assistant's audit records by run ID, oldest first."""
    found: dict[str, list[Record]] = {}
    for row in connection.execute(
        "SELECT action, details_json FROM audit_log "
        "WHERE action LIKE 'next_request.%' AND entity_type = 'claim' AND ? IN ('', entity_id) "
        "AND ? IN ('', json_extract(details_json, '$.run_id')) ORDER BY id",
        (claim_number, run_id),
    ):
        details = json.loads(row["details_json"])
        if details.get("run_id"):
            found.setdefault(details["run_id"], []).append((row["action"], details))
    return found


def _missing(row: sqlite3.Row, records: list[Record]) -> list[Record]:
    """What the row says and the records do not, in the order it happened.

    Only stored facts: a step that the row does not hold is not guessed from a gap.
    """
    attempts = json.loads(row["attempts_json"])
    stops = {details.get("reason") for action, details in records if action == SECURITY_STOP}
    missing: list[Record] = []
    unrecorded = json.loads(row["explanation_json"]).get(UNRECORDED_TOOL)
    if unrecorded:
        steps = {details.get("step") for action, details in records if action == TOOL_CALL}
        for action, details in step_records(unrecorded):
            known = details["step"] in steps if action == TOOL_CALL else details["reason"] in stops
            if not known:
                missing.append((action, details))
    calls = {details.get("attempt"): details for action, details in records if action == MODEL_CALL}
    for item in attempts:
        newest = calls.get(item["attempt"])
        if item["status"] in _NO_CALL and newest is None:
            continue
        used = {name: value for name, value in item.items() if name != "charged_microusd"}
        _add_unless_known(missing, MODEL_CALL, {"step": MODEL_STEP, **used}, newest)
        if item["status"] == UNEXPECTED_TOOL_REQUEST and UNEXPECTED_TOOL_REQUEST not in stops:
            missing.append((SECURITY_STOP, blocked_call_details(item["latency_ms"])))
    ends = [details for action, details in records if action == RUN_FINISHED]
    details = finished_details(
        row["status"],
        row["failure_code"] or "",
        attempts,
        row["tool_executions"],
        row["latency_ms"],
    )
    _add_unless_known(missing, RUN_FINISHED, details, ends[-1] if ends else None)
    if missing and missing[-1][0] == RUN_FINISHED:
        missing[-1][1]["occurred_at"] = row["finished_at"]
    return missing


def _add_unless_known(
    missing: list[Record], action: str, details: dict[str, Any], newest: dict[str, Any] | None
) -> None:
    """The newest record must say what the row says. One that replaces it is marked late."""
    if newest is None:
        missing.append((action, details))
    elif any(newest.get(name) != value for name, value in details.items()):
        missing.append((action, {**details, "late": True}))


def _write_missing(
    database_path: Path, run_id: str, deadline: float | None
) -> tuple[int, int, bool]:
    """How many records were written and are still missing, and whether a lock stopped it."""
    with _read(database_path, deadline) as connection:
        planned = _missing_now(connection, run_id)
    written = failed = 0
    for number, record in enumerate(planned):
        action, details = record
        try:
            with _write(database_path, deadline) as connection:
                if record not in _missing_now(connection, run_id):
                    continue  # another recovery wrote it
                row = _read_run(connection, run_id)
                identity = {"run_id": run_id, "claim_number": row["claim_number"]}
                record_verified_audit(
                    connection,
                    actor_id=row["actor_id"],
                    action=action,
                    entity_type="claim",
                    entity_id=row["claim_number"],
                    details={**identity, **details, "recovered": True},
                )
            written += 1
        except sqlite3.OperationalError:  # locked or unavailable: the others would wait too
            return written, failed + len(planned) - number, True
        except sqlite3.Error:
            failed += 1
    return written, failed, False


def _missing_now(connection: sqlite3.Connection, run_id: str) -> list[Record]:
    row = _read_run(connection, run_id)
    if row is None or row["status"] != NO_DRAFT:
        return []
    return _missing(row, _records(connection, run_id=run_id).get(run_id, []))


def _close(
    database_path: Path,
    run_id: str,
    cutoff: str,
    now: datetime | None,
    deadline: float | None,
) -> bool:
    """End one abandoned run without a draft; its records follow as missing ones."""
    with _write(database_path, deadline) as connection:
        row = _read_run(connection, run_id)
        if row is None or row["status"] != RUNNING or row["started_at"] > cutoff:
            return False
        records = _records(connection, run_id=run_id).get(run_id, [])
        ended = abandoned_end(row["attempts_json"], records)
        values = {"status": NO_DRAFT, **ended, "finished_at": stamp(now)}
        update_run(connection, run_id, row["claim_id"], values)
    return True


@contextmanager
def _read(database_path: Path, deadline: float | None) -> Iterator[sqlite3.Connection]:
    """One snapshot."""
    with closing(connect(database_path)) as connection:
        begin_within(connection, deadline, LOCK_WAIT_MS, write=False)
        yield connection


@contextmanager
def _write(database_path: Path, deadline: float | None) -> Iterator[sqlite3.Connection]:
    with closing(connect(database_path)) as connection:
        begin_within(connection, deadline, LOCK_WAIT_MS)
        with connection:  # commits, or rolls back on any error
            yield connection
