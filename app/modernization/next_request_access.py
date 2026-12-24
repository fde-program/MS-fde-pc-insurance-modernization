"""Trusted actor boundary for the next-request assistant (NR-03).

Every protected read and write of the assistant goes through ``authorize_claim``: the
routes (through ``require_claim_access`` or ``require_claim_action``), each tool
execution, the save step and review. Anything it cannot positively confirm is refused.

The actor ID comes from the server's session lookup or from the run it started, never
from a form field, a query string or model output. The session itself is the local role
picker: simulated identity, not authentication (docs/roles-and-security.md).
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from typing import NoReturn

from fastapi import HTTPException, Request, status

from app.auth import actor_from_row, session_actor_id, verify_csrf
from app.db import connect
from app.domain import Actor, Permission, can
from app.services.common import record_verified_audit as record_audit

logger = logging.getLogger("loss_desk.next_request")

# The same text for every refusal, so it does not tell whether the claim exists.
REFUSED_MESSAGE = "This is not available for your role or this claim."
CLAIM_NOT_FOUND = "not_found"  # audit entity ID when the requested claim does not exist


class Denial(StrEnum):
    NO_SESSION = "no_session"  # no known actor: technical log only, never the audit
    NO_PERMISSION = "no_permission"
    NOT_ASSIGNED = "not_assigned"
    INVALID_FORM_TOKEN = "invalid_form_token"  # noqa: S105 - a reason code, not a secret
    RUN_FROM_OTHER_CLAIM = "run_from_other_claim"


@dataclass(frozen=True, slots=True)
class ClaimAccess:
    """The result of one check. It is true only when access is allowed.

    ``claim_id`` is set only when access is allowed.
    """

    actor: Actor | None = None
    claim_id: int | None = None
    denial: Denial | None = None

    @property
    def allowed(self) -> bool:
        return self.denial is None and self.actor is not None and self.claim_id is not None

    def __bool__(self) -> bool:
        return self.allowed


def authorize_claim(
    connection: sqlite3.Connection,
    actor_id: str | None,
    claim_number: str,
    *required: Permission,
) -> ClaimAccess:
    """Check session actor, permissions, claim and assignment, in that order.

    Nothing about the claim is read until every permission is confirmed.

    ``draft_next_request`` is always needed; ``required`` adds to it (for example a
    tool's ``view_claim``). Everything is read from the database now, so a role change or
    reassignment takes effect on the next call. Read-only and it records nothing, so it
    can run inside the caller's transaction. A database error is raised, never "allowed".
    """
    row = connection.execute("SELECT * FROM actors WHERE id = ?", (actor_id,)).fetchone()
    actor = actor_from_row(row)
    if actor is None:
        return ClaimAccess(denial=Denial.NO_SESSION)
    if not all(can(actor.role, item) for item in (Permission.DRAFT_NEXT_REQUEST, *required)):
        return ClaimAccess(actor, denial=Denial.NO_PERMISSION)
    claim = connection.execute(
        "SELECT id, assigned_actor_id FROM claims WHERE claim_number = ?", (claim_number,)
    ).fetchone()
    # A claim that does not exist is assigned to nobody; the refusal is the same.
    if claim is None or claim["assigned_actor_id"] != actor.id:
        return ClaimAccess(actor, denial=Denial.NOT_ASSIGNED)
    return ClaimAccess(actor, claim["id"])


def require_claim_access(request: Request, claim_number: str) -> ClaimAccess:
    """For reads: the allowed access, or 401/403 with no claim data and a recorded refusal."""
    actor_id = session_actor_id(request)
    with closing(connect(request.app.state.repositories.database_path)) as connection:
        connection.execute("BEGIN")  # role and assignment from one snapshot
        access = authorize_claim(connection, actor_id, claim_number)
    return require_allowed(request, access, claim_number)


def require_allowed(request: Request, access: ClaimAccess, claim_number: str) -> ClaimAccess:
    """The access if it is allowed, or 401/403 as ``require_claim_access`` gives.

    A refusal is recorded in its own transaction: do not call this while holding one.
    """
    if access.denial is Denial.NO_SESSION:
        logger.warning(
            "next_request event=access_refused reason=%s claim=%s",
            Denial.NO_SESSION.value,
            request.app.state.policy_pseudonymizer(claim_number),
        )
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Choose a local role.")
    if not access.allowed:
        refuse(request, access, claim_number, access.denial or Denial.NOT_ASSIGNED)
    return access


def require_claim_action(request: Request, claim_number: str, form_token: str) -> ClaimAccess:
    """For writes: ``require_claim_access`` and then the actor's form token."""
    access = require_claim_access(request, claim_number)
    require_form_token(request, access, claim_number, form_token)
    return access


def require_form_token(
    request: Request, access: ClaimAccess, claim_number: str, form_token: str
) -> None:
    """The allowed actor's form token, or a recorded 403."""
    try:
        verify_csrf(request.app.state.settings.session_secret, access.actor.id, form_token)
    except (HTTPException, TypeError):  # TypeError: a token with non-ASCII characters
        refuse(request, access, claim_number, Denial.INVALID_FORM_TOKEN)


def refuse(request: Request, access: ClaimAccess, claim_number: str, reason: Denial) -> NoReturn:
    """Record a refusal for a known actor, then always raise the generic 403.

    The refusal is already decided. Only now is the claim's stored number looked up, for
    the record and nothing else. The record is its own short transaction: do not call this
    while holding one. If the lookup or the record fails the request is still refused, and
    the technical log says so.
    """
    try:
        with request.app.state.repositories.write() as connection:
            row = connection.execute(
                "SELECT claim_number FROM claims WHERE claim_number = ?", (claim_number,)
            ).fetchone()
            details = {"reason": reason.value}
            if row is not None:
                details["claim_number"] = row["claim_number"]
            record_audit(
                connection,
                actor_id=access.actor.id,
                action="next_request.denied",
                entity_type="claim",
                # Never the requested text: it is user input and may hold anything.
                entity_id=row["claim_number"] if row else CLAIM_NOT_FOUND,
                details=details,
            )
    except Exception as exc:  # noqa: BLE001 - a refusal never depends on its audit record
        logger.warning(
            "next_request event=denial_audit_failed reason=%s claim=%s error=%s",
            reason.value,
            request.app.state.policy_pseudonymizer(claim_number),
            type(exc).__name__,
        )
    raise HTTPException(status.HTTP_403_FORBIDDEN, detail=REFUSED_MESSAGE)
