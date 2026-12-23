"""Shared Week 3 scenario table and synthetic claim builder (started by NR-04).

Expected results are written from docs/week-03/decision-table.md version 0.4, section 6,
not copied from the application's output. NR-06 to NR-10 extend this file.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

from app.config import FIXTURES_DIR
from app.db import connect

TEXTS = {
    "A": "Please review the driver statement already on file and record the verification outcome.",
    "B1": "Please send us a statement describing what happened. Thank you.",
    "B2": "Please send us a repair estimate for the damage. Thank you.",
}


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
