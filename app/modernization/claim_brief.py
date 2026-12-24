"""Claim Brief, part 1: recorded facts (ticket JV-02).

Deterministic and read-only: no model call and no database writes. ``build_facts``
reads only the allow-listed fields of ``Repositories.get_claim()`` used below. The
policyholder's name and address, the loss location, the legacy case reference and
actor names never enter the brief. Live policy coverage is compared with the frozen
snapshot to raise a flag, but its amounts are never part of the result (ADR 0003).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.domain import EvidenceStatus
from app.legacy.coverage import CoverageLine, CoverageView, coverage_view

# Mirrors the decision-review gate in ClaimService.transition.
VERIFIED_RECORDS_FOR_DECISION = 2

FALLBACK_NOTICE = (
    "AI summary unavailable. Showing recorded information only. "
    "No AI summary was generated. AI-based conflict checking was not performed."
)
FALLBACK_REASON_NOT_CONFIGURED = "No AI model is configured for this environment."
BRIEF_OFF_IN_DEMO = "Claim Brief answers are switched off in the synthetic demo."
WITHHELD_NOTICE = (
    "AI summary withheld: the response did not pass safety checks. "
    "Showing recorded information only."
)
AI_BADGE = "AI-generated draft: check cited evidence"

# Short, plain reasons for the fallback notice, keyed by gateway fallback reason.
_FALLBACK_REASON_TEXT = {
    "not_configured": FALLBACK_REASON_NOT_CONFIGURED,
    "missing_credentials": "The model service has no valid credentials in this session.",
    "connection_failure": "The model service could not be reached.",
    "timeout": "The model service did not answer in time.",
    "throttled": "The model service is busy. Try again shortly.",
    "access_denied": "The model service refused access.",
    "output_truncated": "The model reply was cut off before it was complete.",
    "content_filtered": "The model service blocked the reply.",
}
_FALLBACK_REASON_DEFAULT = "The model service returned an error."
COOLDOWN_REASON = "AI answers were just requested for this claim. Wait a few seconds and try again."
BRIEF_COOLDOWN_SECONDS = 15


def fallback_reason_text(reason: str) -> str:
    """Plain-language reason for the fallback notice; never echoes error details."""
    return _FALLBACK_REASON_TEXT.get(reason, _FALLBACK_REASON_DEFAULT)


@dataclass(frozen=True, slots=True)
class EvidenceFact:
    evidence_number: str
    title: str
    category: str
    status: str
    source: str
    checksum_recorded: bool


@dataclass(frozen=True, slots=True)
class AttentionFlag:
    code: str
    message: str
    evidence_numbers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ClaimFacts:
    claim_number: str
    coverage: CoverageView
    evidence: tuple[EvidenceFact, ...]
    verified_count: int
    flags: tuple[AttentionFlag, ...]

    @property
    def evidence_count(self) -> int:
        return len(self.evidence)

    @property
    def unmigrated_labels(self) -> tuple[str, ...]:
        return _unmigrated_labels(self.coverage)


def _all_lines(view: CoverageView) -> tuple[CoverageLine, ...]:
    return (*view.lines, *view.deductibles)


def _unmigrated_labels(view: CoverageView) -> tuple[str, ...]:
    """Limits and deductibles carrying the generation-1 "not migrated" sentinel."""
    return tuple(line.label for line in _all_lines(view) if line.amount_usd is None)


def _amounts(view: CoverageView) -> set[tuple[str, int | None]]:
    # Labels, not codes: generation 1 and 2 name the same line differently.
    return {(line.label, line.amount_usd) for line in _all_lines(view)}


def _evidence_facts(rows: list[Mapping[str, Any]]) -> tuple[EvidenceFact, ...]:
    return tuple(
        EvidenceFact(
            evidence_number=row["evidence_number"],
            title=row["title"],
            category=row["category"],
            status=row["status"],
            source=row["source"],
            checksum_recorded=bool(row["sha256"]),
        )
        for row in rows
    )


def _flags(
    evidence: tuple[EvidenceFact, ...],
    verified_count: int,
    frozen: CoverageView,
    policy_status: str,
    live: CoverageView | None,
) -> tuple[AttentionFlag, ...]:
    flags: list[AttentionFlag] = []
    unmigrated = _unmigrated_labels(frozen)
    if not evidence:
        flags.append(AttentionFlag("no_evidence", "No evidence has been recorded."))
    if verified_count < VERIFIED_RECORDS_FOR_DECISION:
        flags.append(
            AttentionFlag(
                "few_verified",
                f"Fewer than {VERIFIED_RECORDS_FOR_DECISION} verified evidence records "
                f"({verified_count} verified).",
            )
        )
    for status, message in (
        (EvidenceStatus.RECEIVED, "Evidence awaiting review:"),
        (EvidenceStatus.REJECTED, "Evidence rejected:"),
    ):
        numbers = tuple(item.evidence_number for item in evidence if item.status == status)
        if numbers:
            flags.append(AttentionFlag(f"evidence_{status.value.lower()}", message, numbers))
    if unmigrated:
        flags.append(
            AttentionFlag(
                "not_migrated",
                f"{', '.join(unmigrated)}: not migrated from the legacy system. "
                "No amount is on record.",
            )
        )
    awaiting = tuple(item.evidence_number for item in evidence if not item.checksum_recorded)
    if awaiting:
        flags.append(AttentionFlag("checksum_pending", "Checksum awaiting backfill:", awaiting))
    policy_notes = []
    if policy_status != "ACTIVE":
        policy_notes.append(f"The current policy is {policy_status.lower()}.")
    if live is None:
        policy_notes.append("The current policy coverage could not be read.")
    elif _amounts(live) != _amounts(frozen):
        policy_notes.append("The current policy coverage differs from the frozen coverage.")
    if policy_notes:
        policy_notes.append("This claim uses the coverage frozen at first notice.")
        flags.append(AttentionFlag("policy_changed", " ".join(policy_notes)))
    return tuple(flags)


def build_facts(claim: Mapping[str, Any]) -> ClaimFacts:
    """Build the recorded-facts brief from a ``Repositories.get_claim()`` row."""
    frozen = coverage_view(claim["coverage_snapshot"])
    try:
        live: CoverageView | None = coverage_view(json.loads(claim["policy_coverage_json"]))
    except (ValueError, TypeError, AttributeError):
        # A malformed mirror row must not take down the claim page; the frozen
        # snapshot is still authoritative. UnknownCoverageShape is a ValueError.
        live = None
    evidence = _evidence_facts(claim["evidence"])
    verified_count = sum(1 for item in evidence if item.status == EvidenceStatus.VERIFIED)
    return ClaimFacts(
        claim_number=claim["claim_number"],
        coverage=frozen,
        evidence=evidence,
        verified_count=verified_count,
        flags=_flags(evidence, verified_count, frozen, claim["policy_status"], live),
    )
