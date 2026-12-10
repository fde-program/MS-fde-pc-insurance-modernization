from __future__ import annotations

from app.db import connect
from tests.conftest import choose_role, csrf_from


def test_complete_claim_evidence_and_decision_journey(client, app):
    choose_role(client, "maya.chen")
    new_page = client.get("/claims/new?policy_number=JVM-HO-20481")
    token = csrf_from(new_page)
    created = client.post(
        "/claims",
        data={
            "csrf": token,
            "policy_number": "JVM-HO-20481",
            "incident_date": "2026-10-30",
            "loss_type": "Fence impact",
            "summary": "A fallen branch damaged two fence sections after the wind event.",
            "location": "Rear fence at insured property",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    claim_number = created.headers["location"].split("/")[2].split("?")[0]
    assert claim_number.startswith("JVM-CL-")

    claim = app.state.repositories.get_claim(claim_number)
    assert claim["status"] == "SUBMITTED"
    assert claim["coverage_snapshot"]["dwelling"] == 420000

    for index in (1, 2):
        page = client.get(f"/claims/{claim_number}")
        response = client.post(
            f"/claims/{claim_number}/evidence",
            data={
                "csrf": csrf_from(page),
                "title": f"Fence record {index}",
                "category": "estimate" if index == 1 else "statement",
                "source": "Local journey test fixture",
                "body": (f"Evidence {index} records fence damage and a bounded repair note."),
            },
            follow_redirects=False,
        )
        assert response.status_code == 303

    choose_role(client, "priya.nair")
    claim = app.state.repositories.get_claim(claim_number)
    received = [item for item in claim["evidence"] if item["status"] == "RECEIVED"]
    assert len(received) == 2
    for item in received:
        page = client.get(f"/claims/{claim_number}")
        reviewed = client.post(
            f"/evidence/{item['evidence_number']}/review",
            data={
                "csrf": csrf_from(page),
                "review_status": "VERIFIED",
                "note": "Source and text are internally consistent.",
            },
            follow_redirects=False,
        )
        assert reviewed.status_code == 303

    choose_role(client, "eli.brooks")
    page = client.get(f"/claims/{claim_number}")
    moved = client.post(
        f"/claims/{claim_number}/transition",
        data={"csrf": csrf_from(page), "target": "UNDER_REVIEW", "note": "Initial review opened."},
        follow_redirects=False,
    )
    assert moved.status_code == 303
    page = client.get(f"/claims/{claim_number}")
    ready = client.post(
        f"/claims/{claim_number}/transition",
        data={
            "csrf": csrf_from(page),
            "target": "READY_DECISION",
            "note": "Two evidence records verified.",
        },
        follow_redirects=False,
    )
    assert ready.status_code == 303
    page = client.get(f"/claims/{claim_number}")
    missing_amount = client.post(
        f"/claims/{claim_number}/decision",
        data={
            "csrf": csrf_from(page),
            "decision": "APPROVED",
            "reason": "Coverage snapshot and verified evidence support this decision.",
        },
        follow_redirects=True,
    )
    assert "settlement amount" in missing_amount.text

    page = client.get(f"/claims/{claim_number}")
    decided = client.post(
        f"/claims/{claim_number}/decision",
        data={
            "csrf": csrf_from(page),
            "decision": "APPROVED",
            "approved_amount": "2300",
            "reason": "Coverage snapshot and verified evidence support this decision.",
        },
        follow_redirects=False,
    )
    assert decided.status_code == 303

    claim = app.state.repositories.get_claim(claim_number)
    assert claim["status"] == "APPROVED"
    assert claim["decision"] == "APPROVED"
    with connect(app.state.settings.database_path) as connection:
        audit_actions = {
            row["action"]
            for row in connection.execute(
                "SELECT action FROM audit_log WHERE entity_id IN (?, ?)",
                (claim_number, received[0]["evidence_number"]),
            )
        }
        instruction = connection.execute(
            "SELECT pi.* FROM payment_instructions pi "
            "JOIN claims c ON c.id = pi.claim_id WHERE c.claim_number = ?",
            (claim_number,),
        ).fetchone()
    assert {"claim.create", "claim.transition", "claim.decide", "evidence.review"} <= audit_actions
    assert instruction is not None and instruction["status"] == "PENDING"


def test_ready_for_decision_requires_two_verified_records(client):
    choose_role(client, "eli.brooks")
    page = client.get("/claims/JVM-CL-260016")
    token = csrf_from(page)
    first = client.post(
        "/claims/JVM-CL-260016/transition",
        data={"csrf": token, "target": "UNDER_REVIEW", "note": "Adjuster opened review."},
        follow_redirects=False,
    )
    assert first.status_code == 303
    page = client.get("/claims/JVM-CL-260016")
    blocked = client.post(
        "/claims/JVM-CL-260016/transition",
        data={"csrf": csrf_from(page), "target": "READY_DECISION", "note": "Review complete."},
        follow_redirects=True,
    )
    assert "Two verified evidence records are required" in blocked.text
    assert "Ready Decision" not in blocked.text.split("claim-id-line", 1)[-1].split("</div>", 1)[0]
