from __future__ import annotations

from app.db import connect
from tests.conftest import choose_role, csrf_from


def test_server_rejects_forbidden_mutation_even_when_called_directly(client):
    choose_role(client, "maya.chen")
    page = client.get("/claims/JVM-CL-260014")
    response = client.post(
        "/claims/JVM-CL-260014/transition",
        data={
            "csrf": csrf_from(page),
            "target": "READY_DECISION",
            "note": "Forbidden direct call.",
        },
    )
    assert response.status_code == 403
    assert "cannot perform this action" in response.text


def test_csrf_is_required_for_mutations(client):
    choose_role(client, "maya.chen")
    response = client.post(
        "/claims/JVM-CL-260014/evidence",
        data={
            "csrf": "invalid",
            "title": "Injected evidence",
            "category": "statement",
            "source": "test",
            "body": "This request must be rejected before any write occurs.",
        },
    )
    assert response.status_code == 403


def test_untrusted_evidence_is_escaped_in_html(client, app):
    choose_role(client, "maya.chen")
    page = client.get("/claims/JVM-CL-260014")
    body = "Statement <script>window.evil = true</script> evidence body with enough text."
    created = client.post(
        "/claims/JVM-CL-260014/evidence",
        data={
            "csrf": csrf_from(page),
            "title": "Unsafe markup sample",
            "category": "statement",
            "source": "Local security test",
            "body": body,
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    rendered = client.get("/claims/JVM-CL-260014")
    assert "<script>window.evil" not in rendered.text
    assert "&lt;script&gt;window.evil" in rendered.text
    with connect(app.state.settings.database_path) as connection:
        stored = connection.execute(
            "SELECT body FROM evidence WHERE title = 'Unsafe markup sample'"
        ).fetchone()["body"]
    assert stored == body


def test_security_headers_and_same_origin_assets(client):
    response = client.get("/welcome")
    assert response.status_code == 200
    assert "connect-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"
    assert "https://" not in response.text
    assert "http://" not in response.text.replace("http://testserver", "")


def test_json_api_requires_actor_cookie(client):
    assert client.get("/api/claims/JVM-CL-260014").status_code == 401
    choose_role(client, "theo.martin")
    assert client.get("/api/claims/JVM-CL-260014").status_code == 200
    assert client.get("/api/relationships").json()["mode"] == "relational-export-not-neo4j"
