from __future__ import annotations

import json

import pytest

from app.db import connect, transaction
from app.domain import ClaimStatus, DomainError, EvidenceStatus
from app.services.outbox import dispatch_pending


def _drive_claim_to_ready(app, client) -> str:
    """Use the real services to stage a READY_DECISION claim."""
    repositories = app.state.repositories
    maya = repositories.get_actor("maya.chen")
    priya = repositories.get_actor("priya.nair")
    eli = repositories.get_actor("eli.brooks")
    claim_number = app.state.claim_service.create_claim(
        actor=maya,
        policy_number="JVM-HO-20481",
        incident_date="2026-10-29",
        loss_type="Windstorm",
        summary="Wind damage to the garage roof recorded for outbox testing purposes.",
        location="Detached garage",
    )
    for index in (1, 2):
        number = app.state.evidence_service.add(
            actor=maya,
            claim_number=claim_number,
            title=f"Record {index}",
            category="estimate",
            source="Local outbox test fixture",
            body=f"Outbox evidence {index} with enough text to pass validation.",
        )
        app.state.evidence_service.review(
            actor=priya,
            evidence_number=number,
            status=EvidenceStatus.VERIFIED,
            note="Internally consistent.",
        )
    app.state.claim_service.transition(
        actor=eli, claim_number=claim_number, target=ClaimStatus.UNDER_REVIEW, note="Open review."
    )
    app.state.claim_service.transition(
        actor=eli,
        claim_number=claim_number,
        target=ClaimStatus.READY_DECISION,
        note="Both records verified.",
    )
    return claim_number


def test_approval_queues_a_v1_instruction_transactionally(app, client):
    claim_number = _drive_claim_to_ready(app, client)
    eli = app.state.repositories.get_actor("eli.brooks")
    app.state.claim_service.decide(
        actor=eli,
        claim_number=claim_number,
        decision=ClaimStatus.APPROVED,
        reason="Verified evidence supports approval within limits.",
        approved_amount="4300.50",
    )
    with connect(app.state.settings.database_path) as connection:
        row = connection.execute(
            "SELECT pi.* FROM payment_instructions pi JOIN claims c ON c.id = pi.claim_id "
            "WHERE c.claim_number = ?",
            (claim_number,),
        ).fetchone()
    assert row["status"] == "PENDING"
    payload = json.loads(row["payload_json"])
    assert set(payload) == {
        "msgVersion",
        "instructionId",
        "claimNo",
        "polNo",
        "legacyCaseRef",
        "amtCents",
        "currency",
        "approvedAt",
    }
    assert payload["msgVersion"] == "payment-instruction/v1"
    assert payload["amtCents"] == 430050
    assert payload["claimNo"] == claim_number


def test_approval_above_the_frozen_limit_is_refused(app, client):
    claim_number = _drive_claim_to_ready(app, client)
    eli = app.state.repositories.get_actor("eli.brooks")
    with pytest.raises(DomainError, match="exceeds the largest limit frozen"):
        app.state.claim_service.decide(
            actor=eli,
            claim_number=claim_number,
            decision=ClaimStatus.APPROVED,
            reason="Attempting to approve beyond the frozen dwelling limit.",
            approved_amount="500000",
        )


def test_generation_one_sentinel_limits_are_recorded_as_unverifiable(app, client):
    claim_number = _drive_claim_to_ready(app, client)
    sentinel = json.dumps(
        {"schemaVersion": 1, "covLines": [{"cd": "DWEL", "lim": 0}], "dedAmt": 0}, sort_keys=True
    )
    with transaction(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE claims SET coverage_snapshot_json = ? WHERE claim_number = ?",
            (sentinel, claim_number),
        )
    eli = app.state.repositories.get_actor("eli.brooks")
    app.state.claim_service.decide(
        actor=eli,
        claim_number=claim_number,
        decision=ClaimStatus.APPROVED,
        reason="Archived Polaris form consulted manually for the legacy limit.",
        approved_amount="2000",
    )
    with connect(app.state.settings.database_path) as connection:
        detail = connection.execute(
            "SELECT details_json FROM audit_log WHERE action = 'claim.decide' "
            "AND entity_id = ? ORDER BY id DESC LIMIT 1",
            (claim_number,),
        ).fetchone()
    assert json.loads(detail["details_json"])["limit_check"] == "legacy-snapshot-unverified"


def test_denial_queues_nothing_and_decided_claims_are_immutable(app, client):
    claim_number = _drive_claim_to_ready(app, client)
    eli = app.state.repositories.get_actor("eli.brooks")
    app.state.claim_service.decide(
        actor=eli,
        claim_number=claim_number,
        decision=ClaimStatus.DENIED,
        reason="The reported loss is excluded under the frozen policy form.",
    )
    with connect(app.state.settings.database_path) as connection:
        count = connection.execute(
            "SELECT COUNT(*) AS count FROM payment_instructions pi "
            "JOIN claims c ON c.id = pi.claim_id WHERE c.claim_number = ?",
            (claim_number,),
        ).fetchone()["count"]
    assert count == 0
    with pytest.raises(DomainError, match="must be ready for decision"):
        app.state.claim_service.decide(
            actor=eli,
            claim_number=claim_number,
            decision=ClaimStatus.APPROVED,
            reason="Decided claims are immutable; this second decision must fail.",
            approved_amount="100",
        )
    with pytest.raises(DomainError, match="cannot move"):
        app.state.claim_service.transition(
            actor=eli,
            claim_number=claim_number,
            target=ClaimStatus.UNDER_REVIEW,
            note="Reopening is not allowed.",
        )


def test_interrupted_dispatch_resumes_without_losing_instructions(app, client, tmp_path):
    first = _drive_claim_to_ready(app, client)
    second = _drive_claim_to_ready(app, client)
    eli = app.state.repositories.get_actor("eli.brooks")
    for claim_number in (first, second):
        app.state.claim_service.decide(
            actor=eli,
            claim_number=claim_number,
            decision=ClaimStatus.APPROVED,
            reason="Verified evidence supports approval within limits.",
            approved_amount="1200",
        )
    ledger = tmp_path / "outbox-dispatch.log"
    database_path = app.state.settings.database_path

    interrupted = dispatch_pending(database_path, ledger, crash_after=1)
    assert interrupted.interrupted_after == interrupted.dispatched[0]
    with connect(database_path) as connection:
        pending = connection.execute(
            "SELECT COUNT(*) AS count FROM payment_instructions WHERE status = 'PENDING'"
        ).fetchone()["count"]
    assert pending == 2  # the appended instruction was never marked DISPATCHED

    resumed = dispatch_pending(database_path, ledger)
    assert len(resumed.dispatched) == 2 and resumed.interrupted_after is None
    with connect(database_path) as connection:
        pending = connection.execute(
            "SELECT COUNT(*) AS count FROM payment_instructions WHERE status = 'PENDING'"
        ).fetchone()["count"]
    assert pending == 0

    lines = [json.loads(line) for line in ledger.read_text().splitlines()]
    delivered_ids = [line["payload"]["instructionId"] for line in lines]
    # At-least-once: three ledger lines for two instructions; the interrupted one repeats.
    assert len(delivered_ids) == 3
    assert len(set(delivered_ids)) == 2
    assert delivered_ids.count(interrupted.interrupted_after) == 2
