"""Partner-intake review flag for the next-request assistant (NR-06).

``conflict_count`` is read only as "a person should check the intake", never as a severity
or a fact about the claim. A missing or unreadable value raises the flag too: doubt is never
"no conflict". The flag changes no claim status, no offered request and no decision, and
``fnol_submissions`` is never written here.

That a claim created by the ``fnol.bridge`` actor is partner intake is a working assumption
(W3-WA10), not confirmed by the client technical lead.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.db import connect
from app.domain import Permission
from app.legacy.fnol_v1 import BRIDGE_ACTOR_ID
from app.modernization.next_request_access import ClaimAccess, authorize_claim
from app.services.common import record_verified_audit as record_audit

logger = logging.getLogger("loss_desk.next_request")

INTAKE_AUDIT_ACTION = "next_request.intake_flag"
# The longest single wait for a database lock, instead of the usual 10 seconds. It is not a
# limit for the whole record: starting the write and committing it can each wait this long.
LOCK_WAIT_MS = 500


class IntakeState(StrEnum):
    NOT_APPLICABLE = "not_applicable"
    CLEAR = "clear"
    RAISED = "raised"


class IntakeReason(StrEnum):
    COUNT_ABOVE_ZERO = "count_above_zero"
    MISSING = "missing"
    INVALID = "invalid"
    CHECK_FAILED = "check_failed"


class IntakeAction(StrEnum):
    """What a raised flag led to. Fixed codes: they enter the permanent audit log."""

    REVIEW_SHOWN = "human_review_shown"
    DETAILS_WITHHELD = "intake_details_withheld"
    CONFIRMATION_REQUIRED = "approval_requires_confirmation"


MESSAGES = {
    IntakeReason.COUNT_ABOVE_ZERO: "The partner sent a different version of this claim later. "
    "Check the intake details with the partner before relying on them.",
    IntakeReason.MISSING: "The partner intake record for this claim was not found. "
    "Check the intake details before relying on them.",
    IntakeReason.INVALID: "The partner intake record for this claim is unreadable. "
    "Check the intake details before relying on them.",
    IntakeReason.CHECK_FAILED: "The partner intake record could not be checked. "
    "Check the intake details before relying on them.",
}


@dataclass(frozen=True, slots=True)
class IntakeFlag:
    state: IntakeState
    reason: IntakeReason | None = None  # set exactly when the flag is raised

    @property
    def raised(self) -> bool:
        return self.state is IntakeState.RAISED

    @property
    def withhold_details(self) -> bool:
        """The tools leave out what came from the partner's payload (NR-07)."""
        return self.raised

    @property
    def message(self) -> str:
        return MESSAGES[self.reason] if self.reason else ""


def _raised(reason: IntakeReason) -> IntakeFlag:
    return IntakeFlag(IntakeState.RAISED, reason)


def read_intake_flag(connection: sqlite3.Connection, claim_id: int) -> IntakeFlag:
    """The claim's flag now. One SELECT, so it also fits inside a caller's transaction.

    With several submissions for one claim a known conflict comes first, then doubt.
    """
    try:
        rows = connection.execute(
            """
            SELECT c.created_by, s.id AS submission, s.conflict_count
            FROM claims c LEFT JOIN fnol_submissions s ON s.claim_id = c.id
            WHERE c.id = ?
            """,
            (claim_id,),
        ).fetchall()
    except sqlite3.Error as exc:
        logger.warning("next_request event=intake_check_failed error=%s", type(exc).__name__)
        return _raised(IntakeReason.CHECK_FAILED)
    if not rows:  # no such claim: nothing was checked
        return _raised(IntakeReason.CHECK_FAILED)
    counts = [row["conflict_count"] for row in rows if row["submission"] is not None]
    if not counts:
        if rows[0]["created_by"] == BRIDGE_ACTOR_ID:
            return _raised(IntakeReason.MISSING)
        return IntakeFlag(IntakeState.NOT_APPLICABLE)
    # SQLite keeps text, decimals and blobs in an INTEGER column, so the type is checked too.
    if any(type(count) is int and count > 0 for count in counts):
        return _raised(IntakeReason.COUNT_ABOVE_ZERO)
    if any(type(count) is not int or count < 0 for count in counts):
        return _raised(IntakeReason.INVALID)
    return IntakeFlag(IntakeState.CLEAR)


def audit_details(reason: IntakeReason, *actions: IntakeAction) -> dict[str, Any]:
    return {
        "flag": IntakeState.RAISED.value,
        "reason": reason.value,
        "actions": [action.value for action in actions],
    }


def record_activation(
    database_path: Path, actor_id: str | None, claim_number: str, flag: IntakeFlag
) -> ClaimAccess:
    """Record a raised flag once per claim and reason, without a run.

    Returns the actor's access as it is after any wait for a lock: the claim may have been
    reassigned since the page was authorized. If it is refused nothing is recorded, and the
    caller must not show the assistant.

    A repeat only reads. A first record is checked again and written in one short
    transaction, so two openings at once still give one record. Raises ``sqlite3.Error`` if
    the record cannot be written; nothing is left behind then, and access is not known.
    """
    if flag.reason is None:
        raise ValueError("Only a raised flag is recorded.")
    view = Permission.VIEW_CLAIM
    with closing(connect(database_path)) as connection:
        connection.execute(f"PRAGMA busy_timeout = {LOCK_WAIT_MS}")
        if _is_recorded(connection, claim_number, flag.reason):
            connection.execute("BEGIN")  # role and assignment from one snapshot
            return authorize_claim(connection, actor_id, claim_number, view)
        with connection:  # commits, or rolls back on any error
            connection.execute("BEGIN IMMEDIATE")
            access = authorize_claim(connection, actor_id, claim_number, view)
            if not access or _is_recorded(connection, claim_number, flag.reason):
                return access
            record_audit(
                connection,
                actor_id=access.actor.id,
                action=INTAKE_AUDIT_ACTION,
                entity_type="claim",
                entity_id=claim_number,
                details={
                    "claim_number": claim_number,
                    **audit_details(flag.reason, IntakeAction.REVIEW_SHOWN),
                },
            )
            return access


def _is_recorded(connection: sqlite3.Connection, claim_number: str, reason: IntakeReason) -> bool:
    """An activation has no run ID; the record written at a run start does not count."""
    row = connection.execute(
        """
        SELECT 1 FROM audit_log
        WHERE action = ? AND entity_type = 'claim' AND entity_id = ?
          AND json_extract(details_json, '$.reason') = ?
          AND json_extract(details_json, '$.run_id') IS NULL
        LIMIT 1
        """,
        (INTAKE_AUDIT_ACTION, claim_number, reason.value),
    ).fetchone()
    return row is not None
