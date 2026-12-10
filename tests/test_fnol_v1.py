"""Golden contract tests for the legacy FNOL bridge.

These pin the v1 wire shape. If an intake extraction changes any assertion
here, the old partner bridges break; the contract must survive the move.
"""

from __future__ import annotations

import re

from app.db import connect

BRIDGE_KEY = "local-dev-bridge-key"

BASE_PAYLOAD = {
    "submissionId": "TB-0001",
    "polNo": "JVM-HO-20481",
    "dtIncident": "10292026",
    "lossCause": "WIND01",
    "lossDesc": "Wind lifted ridge shingles and water entered the attic overnight.",
    "lossLoc": "Primary dwelling roof",
    "reportedBy": "TEST-BRIDGE",
}


def post_v1(client, payload, key=BRIDGE_KEY):
    return client.post("/api/v1/fnol", json=payload, headers={"X-Bridge-Key": key})


def test_accepted_ack_matches_the_pinned_v1_shape(client):
    response = post_v1(client, BASE_PAYLOAD)
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"status", "claimNo", "caseRef", "dtReceived", "msgVersion"}
    assert body["status"] == "ACCEPTED"
    assert re.fullmatch(r"JVM-CL-\d{6}", body["claimNo"])
    assert re.fullmatch(r"AS400-\d{6}", body["caseRef"])
    assert re.fullmatch(r"\d{8}", body["dtReceived"])
    assert body["msgVersion"] == "fnol-ack/v1"


def test_exact_replay_returns_duplicate_with_the_original_claim(client, app):
    first = post_v1(client, BASE_PAYLOAD).json()
    replay = post_v1(client, BASE_PAYLOAD)
    assert replay.status_code == 200
    body = replay.json()
    assert body["status"] == "DUPLICATE"
    assert body["claimNo"] == first["claimNo"]
    with connect(app.state.settings.database_path) as connection:
        row = connection.execute(
            "SELECT received_count, conflict_count FROM fnol_submissions WHERE submission_id = ?",
            (BASE_PAYLOAD["submissionId"],),
        ).fetchone()
    assert row["received_count"] == 2
    assert row["conflict_count"] == 0


def test_payload_drift_on_a_known_submission_is_a_conflict(client, app):
    first = post_v1(client, BASE_PAYLOAD).json()
    drifted = {**BASE_PAYLOAD, "lossDesc": "SECOND CALL: the bedroom ceiling is now sagging too."}
    conflict = post_v1(client, drifted)
    assert conflict.status_code == 409
    body = conflict.json()
    assert body["status"] == "CONFLICT"
    assert body["errCd"] == "PAYLOADDRIFT"
    assert body["claimNo"] == first["claimNo"]
    with connect(app.state.settings.database_path) as connection:
        audit = connection.execute(
            "SELECT COUNT(*) AS count FROM audit_log WHERE action = 'fnol_v1.conflict'"
        ).fetchone()["count"]
        claims = connection.execute(
            "SELECT COUNT(*) AS count FROM claims WHERE created_by = 'fnol.bridge'"
        ).fetchone()["count"]
    assert audit == 1
    assert claims == 1  # the drifted retry never created a second claim


def test_missing_or_invalid_key_is_rejected_before_any_processing(client, app):
    response = post_v1(client, BASE_PAYLOAD, key="wrong-key")
    assert response.status_code == 401
    assert response.json()["errCd"] == "BADKEY"
    with connect(app.state.settings.database_path) as connection:
        count = connection.execute("SELECT COUNT(*) AS count FROM fnol_submissions").fetchone()
    assert count["count"] == 0


def test_v1_validation_error_codes(client):
    cases = [
        ({**BASE_PAYLOAD, "lossCause": "TREE09"}, "BADCAUSE"),
        ({**BASE_PAYLOAD, "dtIncident": "2026-10-29"}, "BADDATE"),
        ({**BASE_PAYLOAD, "polNo": "JVM-HO-17254"}, "NOPOLICY"),  # expired on the mirror
        ({**BASE_PAYLOAD, "dtIncident": "12252025"}, "BADTERM"),
        ({**BASE_PAYLOAD, "lossDesc": "Too short."}, "VALIDATION"),
        ({key: value for key, value in BASE_PAYLOAD.items() if key != "polNo"}, "MISSINGFLD"),
    ]
    for index, (payload, expected_code) in enumerate(cases):
        payload = {**payload, "submissionId": f"TB-9{index:03d}"}
        response = post_v1(client, payload)
        assert response.status_code == 422, expected_code
        body = response.json()
        assert body["status"] == "REJECTED"
        assert body["errCd"] == expected_code
        assert body["msgVersion"] == "fnol-ack/v1"


def test_bridge_claims_are_attributed_to_the_system_actor_in_the_ui(client):
    body = post_v1(client, BASE_PAYLOAD).json()
    from tests.conftest import choose_role

    choose_role(client, "maya.chen")
    page = client.get(f"/claims/{body['claimNo']}")
    assert page.status_code == 200
    assert "FNOL Partner Bridge" in page.text
    welcome = client.get("/welcome", follow_redirects=True)
    assert "FNOL Partner Bridge" not in welcome.text  # system actors are not personas
