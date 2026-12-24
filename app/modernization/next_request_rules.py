"""Decision table 0.4 for the next-request assistant: rules, exact wording, panel (NR-04).

Plain code, no model. It says which of three requests a claim's records allow:

- A: an internal follow-up for a driver statement that waits for verification;
- B1 or B2: a customer request for a document the adjuster selects.

It never calls a document missing, recommends one or selects one. Every line is switched
off (``APPROVED_LINES`` is empty) until a separate reviewed change switches it on; only the
synthetic demo can have lines of its own (``Assessment.demo_lines``, NR-11). The assumptions
in section 4 of docs/week-03/decision-table.md are not built.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from app.domain import ClaimStatus, EvidenceStatus
from app.modernization.claim_brief import VERIFIED_RECORDS_FOR_DECISION, build_facts

if TYPE_CHECKING:
    from app.modernization.next_request_intake import IntakeFlag
    from app.modernization.next_request_view import PanelRuns

TABLE_VERSION = "0.4"
DRIVER_STATEMENT = "driver statement"
EVIDENCE_TYPES = {
    "statement": "Statement",
    "estimate": "Estimate",
    "photo_note": "Photo note",
    "report": "Report",
}
OPEN_STATUSES = frozenset(
    {ClaimStatus.SUBMITTED, ClaimStatus.UNDER_REVIEW, ClaimStatus.EVIDENCE_REQUIRED}
)

# The phrase catalog. These are the only words a note can be made of.
PHRASES = {
    "A1": "Please review the driver statement already on file and record the verification outcome.",
    "L1": "Please send us",
    "C1": "Thank you.",
}


class Audience(StrEnum):
    EVIDENCE_REVIEWER = "evidence reviewer"
    CUSTOMER = "customer"


@dataclass(frozen=True, slots=True)
class Line:
    """One request of the decision table, with the only phrase IDs that may build it."""

    id: str
    audience: Audience
    label: str
    lead_id: str
    closing_ids: tuple[str, ...] = ()
    evidence_type: str = ""  # customer lines: the type of record the document would be
    description: str = ""


LINES = {
    line.id: line
    for line in (
        Line("A", Audience.EVIDENCE_REVIEWER, "Follow-up on the driver statement", "A1"),
        Line(
            "B1", Audience.CUSTOMER, "Statement", "L1", ("C1",), "statement",
            "a statement describing what happened",
        ),
        Line(
            "B2", Audience.CUSTOMER, "Repair estimate", "L1", ("C1",), "estimate",
            "a repair estimate for the damage",
        ),
    )
}  # fmt: skip

# Switched on for operational use. Empty on purpose: a line is added only by a separate
# reviewed change that cites the recorded confirmation, once the draft route exists (NR-08).
APPROVED_LINES: frozenset[str] = frozenset()


def render_note(line_id: str, lead_id: str, closing_ids: Iterable[str]) -> str:
    """The line's exact text. Any other combination of phrase IDs is refused."""
    line = LINES[line_id]
    closings = tuple(closing_ids)
    if (lead_id, closings) != (line.lead_id, line.closing_ids):
        raise ValueError("These phrases do not form the approved text of this line.")
    lead = PHRASES[lead_id]
    if line.description:
        lead = f"{lead} {line.description}."
    return " ".join((lead, *(PHRASES[item] for item in closings)))


def base_text(line_id: str) -> str:
    line = LINES[line_id]
    return render_note(line_id, line.lead_id, line.closing_ids)


class Outcome(StrEnum):
    OPEN = "open"
    NO_REQUEST = "no_request"
    MANUAL_REVIEW = "manual_review"


@dataclass(frozen=True, slots=True)
class EvidenceOnFile:
    id: int
    number: str
    title: str
    type: str  # trimmed, lower-cased
    status: str
    added_on: str

    @property
    def type_label(self) -> str:
        return EVIDENCE_TYPES.get(self.type, "Unknown type")


@dataclass(frozen=True, slots=True)
class Assessment:
    """What the claim's records allow now. ``offered`` says nothing about approval."""

    status: str
    outcome: Outcome
    reason: str
    message: str
    evidence: tuple[EvidenceOnFile, ...]
    offered: tuple[str, ...]
    coverage: str  # "available", "not_migrated" or "unreadable"
    checksum_pending: tuple[str, ...]
    # Lines that count besides APPROVED_LINES: only ever from next_request_demo.enabled_lines,
    # which gives none outside the synthetic demo.
    demo_lines: frozenset[str] = frozenset()

    @property
    def awaiting_review(self) -> tuple[EvidenceOnFile, ...]:
        return tuple(item for item in self.evidence if item.status == EvidenceStatus.RECEIVED)

    @property
    def statement_waiting(self) -> bool:
        """A statement with any title waits. Without A, the panel then says why (NR-04)."""
        return any(item.type == "statement" for item in self.awaiting_review)

    def on_file(self, line_id: str) -> tuple[EvidenceOnFile, ...]:
        """Records of the type this customer line asks for, whatever their status."""
        return tuple(item for item in self.evidence if item.type == LINES[line_id].evidence_type)

    @property
    def verified_count(self) -> int:
        return sum(item.status == EvidenceStatus.VERIFIED for item in self.evidence)

    @property
    def readiness(self) -> str:
        """The application's own count rules from this status on. A count names no document."""
        if self.outcome is not Outcome.OPEN:
            return ""
        decision = f"at least {VERIFIED_RECORDS_FOR_DECISION} verified records"
        return {
            ClaimStatus.UNDER_REVIEW: f"Ready for decision needs {decision}.",
            ClaimStatus.EVIDENCE_REQUIRED: "Resuming the review needs at least 1 verified record. "
            f"The later move to Ready for decision needs {decision}.",
        }.get(self.status, "")


def _has_known_markers(snapshot: Mapping[str, Any]) -> bool:
    """False when a snapshot names a coverage generation the application does not know.

    ``coverage_view()`` reads any snapshot without ``schema_version`` as generation 2, so an
    unknown ``schemaVersion`` would pass as a coverage line. An unmarked snapshot stays
    generation 2, as that reader defines.
    """
    markers = {
        key: value
        for key, value in snapshot.items()
        if key.replace("_", "").lower() == "schemaversion"
    }
    known = markers in ({}, {"schemaVersion": 1}, {"schema_version": 2})
    return known and all(type(value) is int for value in markers.values())


def assess(claim: Mapping[str, Any], *, demo_lines: frozenset[str] = frozenset()) -> Assessment:
    """Apply decision table 0.4 to a ``Repositories.get_claim()`` row.

    Records it cannot read or does not know give "manual review" and offer nothing.
    """
    evidence = tuple(
        EvidenceOnFile(
            id=row["id"],
            number=row["evidence_number"],
            title=row["title"],
            type=row["category"].strip().lower(),
            status=row["status"],
            added_on=row["created_at"][:10],
        )
        for row in claim["evidence"]
    )
    try:
        coverage = "not_migrated" if build_facts(claim).unmigrated_labels else "available"
        if not _has_known_markers(claim["coverage_snapshot"]):
            coverage = "unreadable"
    except (ValueError, TypeError, AttributeError, KeyError):
        coverage = "unreadable"
    outcome, reason, message = _outcome(claim["status"], coverage, evidence)
    return Assessment(
        status=claim["status"],
        outcome=outcome,
        reason=reason,
        message=message,
        evidence=evidence,
        offered=_offered(evidence) if outcome is Outcome.OPEN else (),
        coverage=coverage,
        checksum_pending=tuple(
            row["evidence_number"] for row in claim["evidence"] if not row["sha256"]
        ),
        demo_lines=demo_lines,
    )


def _outcome(
    status: str, coverage: str, evidence: tuple[EvidenceOnFile, ...]
) -> tuple[Outcome, str, str]:
    if status not in set(ClaimStatus):
        return Outcome.MANUAL_REVIEW, "R-STATUS", "The claim status is not recognised."
    if status == ClaimStatus.READY_DECISION:
        return Outcome.NO_REQUEST, "R-READY", "The claim is ready for decision."
    if status not in OPEN_STATUSES:
        return Outcome.NO_REQUEST, "R-DECIDED", "The claim is already decided."
    if coverage == "unreadable":
        message = "The coverage recorded on this claim cannot be read."
        return Outcome.MANUAL_REVIEW, "R-COVERAGE-UNREADABLE", message
    unclear = [
        item.number
        for item in evidence
        if item.type not in EVIDENCE_TYPES or item.status not in set(EvidenceStatus)
    ]
    if unclear:
        message = f"Evidence with an unknown type or status: {', '.join(unclear)}."
        return Outcome.MANUAL_REVIEW, "R-UNCLASSIFIED", message
    return Outcome.OPEN, "", ""


def _offered(evidence: tuple[EvidenceOnFile, ...]) -> tuple[str, ...]:
    waiting = [
        item
        for item in evidence
        if item.type == "statement"
        and item.title.strip().lower() == DRIVER_STATEMENT
        and item.status == EvidenceStatus.RECEIVED
    ]
    # The text says "the driver statement", so it is offered only when there is exactly one.
    return ("A", "B1", "B2") if len(waiting) == 1 else ("B1", "B2")


def check_selection(
    assessment: Assessment, line_id: object, *, usable: Collection[str] | None = None
) -> str | None:
    """The selected line if it is switched on and offered on this claim now, else None.

    The value comes from a form, so it is matched against known IDs and never echoed.
    ``usable`` is for the demo preview and tests; operational code leaves it out, and then
    only ``APPROVED_LINES`` and, in the synthetic demo, the assessment's ``demo_lines`` count.
    """
    switched_on = APPROVED_LINES | assessment.demo_lines if usable is None else usable
    if isinstance(line_id, str) and line_id in assessment.offered and line_id in switched_on:
        return line_id
    return None


def fingerprint(
    assessment: Assessment, line_id: str, *, intake_state: str = "", intake_reason: str = ""
) -> str:
    """``fp1``: changes when a fact behind the request changes, so an old draft goes stale.

    NR-06 supplies the intake flag's state and reason.
    """
    facts = {
        "status": assessment.status,
        "evidence": sorted([item.id, item.type, item.status] for item in assessment.evidence),
        "coverage": assessment.coverage,
        "intake": [intake_state, intake_reason],
        "line": line_id,
        "table": TABLE_VERSION,
    }
    return "fp1:" + hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class NextRequestPanel:
    """What the claim page shows. ``assessment`` is None when the records cannot be read.

    ``intake`` is only shown beside the rules' result; no rule reads it (NR-06). ``runs`` are
    the stored runs, or None when they cannot be read, and ``drafting_problem`` says why AI
    drafting is unavailable (NR-09).
    """

    assessment: Assessment | None
    preview: bool = False
    selected: Line | None = None
    text: str = ""
    error: str = ""
    intake: IntakeFlag | None = None
    runs: PanelRuns | None = None
    drafting_problem: str = ""

    @property
    def customer_lines(self) -> tuple[Line, ...]:
        return tuple(line for line in LINES.values() if line.audience is Audience.CUSTOMER)

    def is_offered(self, line_id: str) -> bool:
        return self.assessment is not None and line_id in self.assessment.offered

    @property
    def switched_on(self) -> tuple[str, ...]:
        """Offered on this claim and approved, for operational use or for the synthetic demo.
        The preview never is."""
        if self.assessment is None or self.preview:
            return ()
        return tuple(line_id for line_id in LINES if check_selection(self.assessment, line_id))

    def can_prepare(self, line_id: str) -> bool:
        """Whether to show the control. The server checks every request again."""
        return line_id in self.switched_on and not self.drafting_problem


def build_panel(
    claim: Mapping[str, Any],
    *,
    preview: bool = False,
    choice: str | None = None,
    demo_lines: frozenset[str] = frozenset(),
) -> NextRequestPanel:
    """The panel for the assigned adjuster. The caller has already checked access.

    ``preview`` is set only by scripts/next_request_preview.py, on its own database. It
    shows the base text of a chosen line; it switches nothing on, saves nothing and sends
    nothing. Without it ``choice`` is ignored.
    """
    assessment = assess(claim, demo_lines=demo_lines)
    if not preview or choice is None or not assessment.offered:
        return NextRequestPanel(assessment, preview)
    line_id = check_selection(assessment, choice, usable=LINES)
    if line_id is None:
        error = "Choose one of the requests listed for this claim."
        return NextRequestPanel(assessment, preview, error=error)
    return NextRequestPanel(assessment, preview, LINES[line_id], base_text(line_id))
