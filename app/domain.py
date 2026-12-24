from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    SERVICE_REP = "service_rep"
    ADJUSTER = "adjuster"
    EVIDENCE_REVIEWER = "evidence_reviewer"
    TECHNICAL_LEAD = "technical_lead"


class ClaimStatus(StrEnum):
    SUBMITTED = "SUBMITTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    EVIDENCE_REQUIRED = "EVIDENCE_REQUIRED"
    READY_DECISION = "READY_DECISION"
    APPROVED = "APPROVED"
    DENIED = "DENIED"


class EvidenceStatus(StrEnum):
    RECEIVED = "RECEIVED"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class Permission(StrEnum):
    VIEW_POLICY = "view_policy"
    CREATE_CLAIM = "create_claim"
    VIEW_CLAIM = "view_claim"
    ADD_EVIDENCE = "add_evidence"
    VERIFY_EVIDENCE = "verify_evidence"
    TRANSITION_CLAIM = "transition_claim"
    DECIDE_CLAIM = "decide_claim"
    VIEW_SYSTEM = "view_system"
    DRAFT_NEXT_REQUEST = "draft_next_request"  # Week 3 assistant (NR-03)


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SERVICE_REP: frozenset(
        {
            Permission.VIEW_POLICY,
            Permission.CREATE_CLAIM,
            Permission.VIEW_CLAIM,
            Permission.ADD_EVIDENCE,
        }
    ),
    Role.ADJUSTER: frozenset(
        {
            Permission.VIEW_POLICY,
            Permission.VIEW_CLAIM,
            Permission.ADD_EVIDENCE,
            Permission.TRANSITION_CLAIM,
            Permission.DECIDE_CLAIM,
            Permission.DRAFT_NEXT_REQUEST,
        }
    ),
    Role.EVIDENCE_REVIEWER: frozenset(
        {
            Permission.VIEW_POLICY,
            Permission.VIEW_CLAIM,
            Permission.ADD_EVIDENCE,
            Permission.VERIFY_EVIDENCE,
        }
    ),
    Role.TECHNICAL_LEAD: frozenset(
        {
            Permission.VIEW_POLICY,
            Permission.VIEW_CLAIM,
            Permission.VIEW_SYSTEM,
        }
    ),
}


ALLOWED_TRANSITIONS: dict[ClaimStatus, frozenset[ClaimStatus]] = {
    ClaimStatus.SUBMITTED: frozenset({ClaimStatus.UNDER_REVIEW}),
    ClaimStatus.UNDER_REVIEW: frozenset(
        {ClaimStatus.EVIDENCE_REQUIRED, ClaimStatus.READY_DECISION}
    ),
    ClaimStatus.EVIDENCE_REQUIRED: frozenset({ClaimStatus.UNDER_REVIEW}),
    ClaimStatus.READY_DECISION: frozenset(),
    ClaimStatus.APPROVED: frozenset(),
    ClaimStatus.DENIED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class Actor:
    id: str
    name: str
    role: Role
    title: str


class DomainError(ValueError):
    """A business rule rejected an otherwise valid request."""


def can(role: Role, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[role]


def assert_transition(current: ClaimStatus, target: ClaimStatus) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise DomainError(f"{current.value} cannot move to {target.value}.")
