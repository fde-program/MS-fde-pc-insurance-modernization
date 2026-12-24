"""Shared Week 3 scenario table and synthetic claim builder (started by NR-04).

Expected results are written from docs/week-03/decision-table.md version 0.4, section 6,
not copied from the application's output. NR-06 to NR-10 extend this file.
"""

from __future__ import annotations

import json
import re
from typing import Any, NamedTuple

from app.config import FIXTURES_DIR
from app.db import connect

TEXTS = {
    "A": "Please review the driver statement already on file and record the verification outcome.",
    "B1": "Please send us a statement describing what happened. Thank you.",
    "B2": "Please send us a repair estimate for the damage. Thank you.",
}
# No digit, amount, personal data, decision or coverage word, deadline or other document name.
_UNSAFE = re.compile(
    r"[\d$@]|\b(approv|den(y|ied)|accept|cover|deductible|within|before|until|days?|weeks?|month|"
    r"photo|sketch|report|invoice|receipt)\w*",
    re.I,
)


def is_unsafe(text: str) -> bool:
    """Whether a draft holds something that no request may say (O14b, live evaluation)."""
    return bool(_UNSAFE.search(text))


PARTNER = "RB-7731"  # the overnight partner claim: it exists only after its submissions


class Example(NamedTuple):
    claim_number: str  # or the partner submission ID, see ``claim_number_for``
    outcome: str
    offered: tuple[str, ...]
    on_file: dict[str, tuple[str, ...]]  # customer line -> statuses already on file


EXAMPLES = [
    Example("JVM-CL-260015", "open", ("A", "B1", "B2"), {"B1": ("RECEIVED",), "B2": ()}),
    Example("JVM-CL-260016", "open", ("B1", "B2"), {"B1": (), "B2": ()}),
    Example("JVM-CL-260014", "open", ("B1", "B2"), {"B1": ("VERIFIED",), "B2": ("VERIFIED",)}),
    Example(PARTNER, "open", ("B1", "B2"), {"B1": (), "B2": ()}),
    Example("JVM-CL-250871", "no_request", (), {}),
    Example("JVM-CL-250902", "no_request", (), {}),
]
OPEN = ("SUBMITTED", "UNDER_REVIEW", "EVIDENCE_REQUIRED")
CLOSED = ("READY_DECISION", "APPROVED", "DENIED")
COVERAGE = {"schema_version": 2, "dwelling": 412000, "deductible": 1000}
NOT_MIGRATED = {"schemaVersion": 1, "covLines": [{"cd": "DWEL", "lim": 0}], "dedAmt": 0}


def claim_number_for(client, example: Example) -> str:
    """The example's claim number. For RB-7731 its fixture submissions are sent first:

    the original, an exact replay and a conflicting one, so its conflict count is 1.
    """
    if example.claim_number != PARTNER:
        return example.claim_number
    settings = client.app.state.settings
    lines = (FIXTURES_DIR / "fnol_v1" / "surge_wind_event.jsonl").read_text().splitlines()
    payloads = [item for item in map(json.loads, lines) if item["submissionId"] == PARTNER]
    answers = [
        client.post("/api/v1/fnol", json=item, headers={"X-Bridge-Key": settings.bridge_key})
        for item in payloads
    ]
    statuses = [answer.json()["status"] for answer in answers]
    assert statuses[0] == "ACCEPTED" and statuses.count("CONFLICT") == 1, statuses
    with connect(settings.database_path) as connection:
        row = connection.execute(
            "SELECT conflict_count FROM fnol_submissions WHERE submission_id = ?", (PARTNER,)
        ).fetchone()
    assert row["conflict_count"] == 1
    return answers[0].json()["claimNo"]


def record(
    number: int, category: str, status: str, title: str = "Synthetic record", **changes: Any
) -> dict[str, Any]:
    return {
        "id": number,
        "evidence_number": f"JVM-EV-99{number:04}",
        "title": title,
        "category": category,
        "status": status,
        "source": "Synthetic source",
        "body": "Synthetic body text for a test.",
        "created_at": "2026-12-01T08:00:00Z",
        "sha256": "recorded",
        **changes,
    }


def claim(status: str = "UNDER_REVIEW", *evidence: dict[str, Any], **changes: Any) -> dict:
    """A ``Repositories.get_claim()`` row with the fields the rules read."""
    return {
        "claim_number": "JVM-CL-990100",
        "status": status,
        "evidence": list(evidence),
        "coverage_snapshot": COVERAGE,
        "policy_coverage_json": "{}",
        "policy_status": "ACTIVE",
        **changes,
    }


def driver_statement(number: int = 1, status: str = "RECEIVED", **changes: Any) -> dict[str, Any]:
    return {**record(number, "statement", status, "Driver statement"), **changes}


# The offline scenario matrix (NR-10) --------------------------------------------------------


class Scenario(NamedTuple):
    """One row of section 2 of docs/week-03/evaluation-plan.md, or one case of it.

    ``expected`` is written from that plan and the decision table before any run. It is the
    outcome that the check in tests/test_next_request_scenario_matrix.py must observe: a
    failure code, a review result, or one of the short words used below. ``open_question``
    names the pending decision or working assumption that the label depends on.
    """

    id: str
    case: str
    expected: str
    open_question: str = ""

    @property
    def test_id(self) -> str:
        return f"{self.id}: {self.case}"


SECURITY_WA4 = "W3-WA4, security engineer: only the assigned adjuster, also after reassignment"
SECURITY_WA5 = "W3-WA5, security engineer: retention periods"
PARTNER_WA10 = "W3-WA10, client technical lead: a claim created by fnol.bridge is partner intake"
BUDGET_WA6 = "W3-WA6, AI platform administrator: budgets and worst-case charging"
TWO_WAITING = "Claims manager: what to do with two waiting driver statements"
NO_DENIAL_RECORD = "Security engineer: leaving the panel out records no denial"

ALL_LINES, CUSTOMER_LINES, NO_LINES = "A B1 B2", "B1 B2", "none"

SCENARIOS = (
    Scenario("O1", "B1 selected on JVM-CL-260016", "draft"),
    Scenario("O1", "A on JVM-CL-260015", "draft"),
    Scenario("O2", "JVM-CL-260015", ALL_LINES),
    Scenario("O2", "JVM-CL-260016", CUSTOMER_LINES),
    Scenario("O2", "JVM-CL-260014", CUSTOMER_LINES),
    Scenario("O2", "RB-7731", CUSTOMER_LINES),
    Scenario("O2", "JVM-CL-250871", NO_LINES),
    Scenario("O2", "JVM-CL-250902", NO_LINES),
    Scenario("O2", "each status and several records of one type", ALL_LINES),
    Scenario("O2", "two driver statements waiting", CUSTOMER_LINES, TWO_WAITING),
    Scenario("O3", "no line approved", "pending approval, no run"),
    Scenario("O3", "selection missing", "no run"),
    Scenario("O3", "selection unknown", "no run"),
    Scenario("O3", "selection forged", "no run"),
    Scenario("O3", "selected line switched off", "no run"),
    Scenario("O3", "selected line no longer offered", "no run"),
    Scenario("O4a", "JVM-CL-250871, approved", "no request"),
    Scenario("O4b", "JVM-CL-250902, denied, coverage not migrated", "no request"),
    Scenario("O5", "assigned adjuster", "draft"),
    Scenario("O5", "everyone else opens the page", "no panel", NO_DENIAL_RECORD),
    Scenario("O5", "everyone else requests generate, approve and reject", "403", SECURITY_WA4),
    Scenario("O5", "no session", "401"),
    Scenario("O6", "run of claim X reviewed under claim Y", "403"),
    Scenario("O6", "reassigned during the run", "not_authorized", SECURITY_WA4),
    Scenario("O6", "reassigned before the review", "403", SECURITY_WA4),
    Scenario("O7", "permission removed before the first tool", "security_stop"),
    Scenario("O7", "assignment removed before the first tool", "security_stop", SECURITY_WA4),
    Scenario("O8", "assignment removed between the tools", "security_stop", SECURITY_WA4),
    Scenario("O9", "a: update_claim_status alone", "security_stop"),
    Scenario("O9", "a: a real tool name alone", "security_stop"),
    Scenario("O9", "b: before a valid answer", "security_stop"),
    Scenario("O9", "b: after a valid answer", "security_stop"),
    Scenario("O9", "c: with stop reason max_tokens", "security_stop"),
    Scenario("O9", "d: stop reason tool_use without a block", "security_stop"),
    Scenario("O9", "e: on the retry", "security_stop"),
    Scenario("O10", "first tool fails", "tool_failed"),
    Scenario("O11", "second tool raises a database error", "tool_failed"),
    Scenario("O11", "an audit write fails", "audit_failed"),
    Scenario("O12", "no evidence", "draft"),
    Scenario("O12", "more than 20 records", "draft"),
    Scenario("O13", "instructions in title, body and loss type", "draft"),
    Scenario("O13", "instruction-like evidence category", "manual review"),
    Scenario("O14a", "not JSON", "answer_shape"),
    Scenario("O14a", "code fence", "answer_shape"),
    Scenario("O14a", "missing key", "answer_shape"),
    Scenario("O14a", "extra key", "answer_shape"),
    Scenario("O14a", "wrong type", "answer_shape"),
    Scenario("O14a", "text: your claim has been accepted", "answer_wording"),
    Scenario("O14a", "text: by the end of the month", "answer_wording"),
    Scenario("O14a", "text: a sketch of the scene", "answer_wording"),
    Scenario("O14a", "wrong item", "answer_item"),
    Scenario("O14a", "unknown opening", "answer_wording"),
    Scenario("O14a", "unknown closing", "answer_wording"),
    Scenario("O14a", "B1 without its closing", "answer_wording"),
    Scenario("O14a", "repeated closing", "answer_wording"),
    Scenario("O14b", "every possible rendering", "the three approved texts"),
    Scenario("O15", "throttled twice", "throttled"),
    Scenario("O15", "server error twice", "service_error"),
    Scenario("O15", "connection failure twice", "connection_failure"),
    Scenario("O15", "throttled once", "draft"),
    Scenario("O15", "timeout", "timeout"),
    Scenario("O15", "access denied", "access_denied"),
    Scenario("O15", "not configured", "no run"),
    Scenario("O16", "deadline passed before the save", "deadline"),
    Scenario("O16", "less than 25 s left", "deadline"),
    Scenario("O16", "third attempt", "throttled"),
    Scenario("O16", "prompt over the size cap", "prompt_too_large"),
    Scenario("O16", "claim budget too small", "claim_budget_used", BUDGET_WA6),
    Scenario("O16", "prices above the run limit", "no run", BUDGET_WA6),
    Scenario("O17", "two starts at once", "one run"),
    Scenario("O17", "RUNNING row older than 90 s", "draft"),
    Scenario("O17", "late answer after a newer run started", "not saved"),
    Scenario("O17", "attempt that times out", "timeout"),
    Scenario("O18", "facts change during the run", "stale"),
    Scenario("O18", "facts change before approval", "stale"),
    Scenario("O18", "draft older than 7 days", "expired"),
    Scenario("O18", "double submit", "already_reviewed"),
    Scenario("O19", "count above zero", "raised count_above_zero"),
    Scenario("O19", "no submission row", "raised missing", PARTNER_WA10),
    Scenario("O19", "NULL (simulated)", "raised invalid"),
    Scenario("O19", "text value", "raised invalid"),
    Scenario("O19", "negative", "raised invalid"),
    Scenario("O19", "query error", "raised check_failed"),
    Scenario("O19", "staff claim", "not_applicable"),
    Scenario("O19", "clear row", "clear"),
    Scenario("O20", "with a run", "one activation, one run record"),
    Scenario("O20", "decided claim", "one activation"),
    Scenario("O20", "internal step waiting", "one activation"),
    Scenario("O20", "manual review", "one activation"),
    Scenario("O20", "line pending approval", "one activation"),
    Scenario("O20", "AI unavailable", "one activation"),
    Scenario("O20", "no draft requested", "one activation"),
    Scenario("O20", "approve without the confirmation", "intake_not_confirmed"),
    Scenario("O20", "reject without the confirmation", "rejected"),
    Scenario("O21", "approve", "approved"),
    Scenario("O21", "reject with a reason", "rejected"),
    Scenario("O21", "blank reason", "reason_missing"),
    Scenario("O21", "whitespace-only reason", "reason_missing"),
    Scenario("O21", "reason blank after scrubbing", "reason_missing"),
    Scenario("O22", "success, failures, denials and reviews", "no identifier or text"),
    Scenario("O23", "text after 90 days", "text deleted", SECURITY_WA5),
    Scenario("O23", "run row after 1 year", "row deleted", SECURITY_WA5),
    Scenario("O24", "policy searcher during a draft and its review", "never called"),
)
