"""The adjuster's review of a draft: approve, or reject with a reason (NR-09).

``review_draft`` checks everything and stores the result in one transaction: access, that the
run belongs to this claim, an open draft under 7 days old, unchanged facts, and the intake
confirmation or the reason. A refusal changes nothing and is recorded.

A review accepts or rejects a text. It never sends anything, changes a claim status, or
touches evidence, decisions or payments. Only the run row and the audit log are written.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.db import transaction
from app.domain import Permission
from app.modernization.claim_brief_model import _scrubber  # the Week 1 scrubber, unchanged
from app.modernization.next_request_access import ClaimAccess, authorize_claim
from app.modernization.next_request_demo import enabled_lines
from app.modernization.next_request_intake import IntakeFlag, read_intake_flag
from app.modernization.next_request_rules import Assessment, assess, check_selection, fingerprint
from app.modernization.next_request_store import (
    APPROVED,
    DRAFT,
    REJECTED,
    SUPERSEDED,
    stamp,
    update_run,
)
from app.repositories import Repositories
from app.services.common import record_verified_audit as record_audit

logger = logging.getLogger("loss_desk.next_request")

DRAFT_LIFETIME = timedelta(days=7)  # from the start of the run
MAX_REASON_CHARS = 500
INTAKE_CONFIRMATION = "I reviewed the partner intake"

_PLACEHOLDER = re.compile(
    r"\[(?:policyholder|address|location|person|case reference|record number|email|phone)\]"
)


class Result(StrEnum):
    """What a review request led to. Only the first two store anything on the run."""

    APPROVED = "approved"
    REJECTED = "rejected"
    STALE = "stale"
    REPLACED = "replaced"
    NO_OPEN_DRAFT = "no_open_draft"
    EXPIRED = "expired"
    ALREADY_REVIEWED = "already_reviewed"
    INTAKE_NOT_CONFIRMED = "intake_not_confirmed"
    NOT_AUTHORIZED = "not_authorized"
    OTHER_CLAIM = "other_claim"
    REASON_MISSING = "reason_missing"
    REASON_TOO_LONG = "reason_too_long"


SAVED = frozenset({Result.APPROVED, Result.REJECTED})
# The recorded reason of each refusal. A reason that has to be written again is a form error,
# not a refused review, and is not recorded.
_RECORDED_REFUSALS = {
    Result.STALE: "stale",
    Result.REPLACED: "stale",
    Result.NO_OPEN_DRAFT: "stale",
    Result.EXPIRED: "expired",
    Result.ALREADY_REVIEWED: "already_reviewed",
    Result.INTAKE_NOT_CONFIRMED: "intake_not_confirmed",
    Result.NOT_AUTHORIZED: "not_authorized",
    Result.OTHER_CLAIM: "not_authorized",
}
MESSAGES = {
    Result.APPROVED: "Approved. Nothing was sent. Claim status unchanged.",
    Result.REJECTED: "Rejected. Reason recorded. Nothing was sent.",
    Result.STALE: "Not saved: the claim's records changed after this draft was prepared. "
    "It can no longer be approved or rejected.",
    Result.REPLACED: "Not saved: a newer draft has replaced this one.",
    Result.NO_OPEN_DRAFT: "Not saved: there is no open draft to review.",
    Result.EXPIRED: "Not saved: this draft is older than 7 days. It can no longer be approved "
    "or rejected.",
    Result.ALREADY_REVIEWED: "Not saved: this draft was already reviewed. The first review stays.",
    Result.INTAKE_NOT_CONFIRMED: f'Not approved: first confirm "{INTAKE_CONFIRMATION}".',
    Result.REASON_MISSING: "Not rejected: write a reason. Personal details are removed before "
    "it is saved, so they are not enough on their own.",
    Result.REASON_TOO_LONG: f"Not rejected: the reason can have at most {MAX_REASON_CHARS} "
    "characters, including the labels that replace personal details.",
}
NOT_SAVED_MESSAGE = "The review could not be saved and recorded. Nothing changed. Try again."


def is_expired(started_at: str, now: datetime) -> bool:
    return started_at <= stamp(now - DRAFT_LIFETIME)


def is_current(assessment: Assessment, flag: IntakeFlag, line_id: str, stored: str) -> bool:
    """The facts are those of the run's start and its request is still available.

    The same check as before every model attempt and at the save (NR-08).
    """
    now = fingerprint(assessment, line_id, intake_state=flag.state, intake_reason=flag.reason or "")
    return now == stored and check_selection(assessment, line_id) is not None


def clean_reason(claim: Mapping[str, Any], reason: str) -> tuple[str, Result | None]:
    """The reason as it may be stored, or why it cannot be.

    Invisible characters go first: inside a name they would hide it from the scrubber. A
    reason needs at least one letter or digit besides the scrubber's own labels. The limit
    holds for the text as written, so that a long one is never processed, and as stored.
    """
    reason = reason.replace("\r\n", "\n")
    if not reason.strip():
        return "", Result.REASON_MISSING
    if len(reason) > MAX_REASON_CHARS:
        return "", Result.REASON_TOO_LONG
    kinds = [(char, unicodedata.category(char)) for char in reason]
    visible = "".join(
        " " if kind == "Cc" else char for char, kind in kinds if kind not in ("Cf", "Cs")
    )
    text = _scrubber(claim)(visible).strip()
    if not any(char.isalnum() for char in _PLACEHOLDER.sub("", text)):
        return "", Result.REASON_MISSING
    if len(text) > MAX_REASON_CHARS:
        return "", Result.REASON_TOO_LONG
    return text, None


def review_draft(
    database_path: Path,
    actor_id: str | None,
    claim_number: str,
    run_id: str,
    *,
    approve: bool,
    reason: str = "",
    intake_confirmed: bool = False,
    now: datetime | None = None,
    demo_lines: frozenset[str] | None = None,
) -> tuple[Result, ClaimAccess]:
    """Approve or reject one draft, or refuse and record why.

    ``actor_id`` comes from the session; the claim number and the run ID from the address, so
    both are only looked up. ``demo_lines`` is ``Settings.demo_lines``. Everything is read after
    any wait for the lock. If the review or
    its audit record cannot be stored, neither is, and the error is raised. A refusal holds
    whether or not it can be recorded.
    """
    refused: tuple[Result, ClaimAccess] | None = None
    try:
        with transaction(database_path) as connection:
            access = authorize_claim(connection, actor_id, claim_number, Permission.VIEW_CLAIM)
            result = _review(
                connection,
                access,
                claim_number,
                run_id,
                approve,
                reason,
                intake_confirmed,
                now,
                demo_lines,
            )
            if result not in SAVED:
                refused = (result, access)
                _record_refusal(connection, actor_id, claim_number, run_id, result)
    except sqlite3.Error as exc:
        if refused is None:
            raise
        _log_unrecorded(exc)
    return refused or (result, access)


def record_refused_access(
    database_path: Path, actor_id: str | None, claim_number: str, run_id: str
) -> None:
    """The review record for someone the access boundary stopped before the review began."""
    try:
        with transaction(database_path) as connection:
            _record_refusal(connection, actor_id, claim_number, run_id, Result.NOT_AUTHORIZED)
    except sqlite3.Error as exc:
        _log_unrecorded(exc)


def _review(
    connection: sqlite3.Connection,
    access: ClaimAccess,
    claim_number: str,
    run_id: str,
    approve: bool,
    reason: str,
    intake_confirmed: bool,
    now: datetime | None,
    demo_lines: frozenset[str] | None,
) -> Result:
    if not access:
        return Result.NOT_AUTHORIZED
    run = connection.execute(
        "SELECT * FROM next_request_runs WHERE run_id = ? AND claim_id = ?",
        (run_id, access.claim_id),
    ).fetchone()
    if run is None:  # another claim's run, or no run at all: the answer is the same
        return Result.OTHER_CLAIM
    if run["status"] in (APPROVED, REJECTED):
        return Result.ALREADY_REVIEWED
    if run["status"] != DRAFT:
        return Result.REPLACED if run["status"] == SUPERSEDED else Result.NO_OPEN_DRAFT
    now = now or datetime.now(UTC)
    if is_expired(run["started_at"], now):
        return Result.EXPIRED
    claim = Repositories.read_claim(connection, claim_number)
    flag = read_intake_flag(connection, access.claim_id)
    line_id = json.loads(run["explanation_json"])["line"]
    assessment = assess(claim, demo_lines=enabled_lines(connection, demo_lines))
    if not is_current(assessment, flag, line_id, run["fingerprint"]):
        return Result.STALE
    values = {"reviewed_by": access.actor.id, "reviewed_at": stamp(now)}
    details: dict[str, Any] = {"reason_recorded": not approve}
    if approve:
        if flag.raised:
            if not intake_confirmed:
                return Result.INTAKE_NOT_CONFIRMED
            details["intake_confirmed"] = True
        values["status"] = APPROVED
    else:
        text, problem = clean_reason(claim, reason)
        if problem:
            return problem
        values |= {"status": REJECTED, "rejection_reason": text}
    update_run(connection, run_id, access.claim_id, values, status=DRAFT)
    result = Result.APPROVED if approve else Result.REJECTED
    record_audit(
        connection,
        actor_id=access.actor.id,
        action=f"next_request.{result}",
        entity_type="claim",
        entity_id=claim_number,
        details={"run_id": run_id, "claim_number": claim_number, **details},
    )
    return result


def _record_refusal(
    connection: sqlite3.Connection,
    actor_id: str | None,
    claim_number: str,
    run_id: str,
    result: Result,
) -> None:
    """Only stored values: an ID from the request that does not exist could be any text."""
    reason = _RECORDED_REFUSALS.get(result)
    claim = connection.execute(
        "SELECT claim_number FROM claims WHERE claim_number = ?", (claim_number,)
    ).fetchone()
    actor = connection.execute("SELECT id FROM actors WHERE id = ?", (actor_id,)).fetchone()
    if reason is None or actor is None or claim is None:
        return
    run = connection.execute(
        "SELECT run_id FROM next_request_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    record_audit(
        connection,
        actor_id=actor["id"],
        action="next_request.review_refused",
        entity_type="claim",
        entity_id=claim["claim_number"],
        details={
            "run_id": run["run_id"] if run else None,
            "claim_number": claim["claim_number"],
            "reason": reason,
        },
    )


def _log_unrecorded(exc: Exception) -> None:
    logger.warning("next_request event=review_refusal_not_recorded error=%s", type(exc).__name__)
