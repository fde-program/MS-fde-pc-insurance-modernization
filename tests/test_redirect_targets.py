"""Redirects after a form go to a page the server chose (CodeQL py/url-redirection).

The claim number in the redirect is the stored one, never the text of the request URL.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from app.auth import csrf_token
from app.modernization import next_request_review as review
from tests.conftest import choose_role
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_draft_support import DRIVER_CLAIM, business_tables

SECRET = "test-only-secret"  # noqa: S105
STORED = "JVM-CL-STORED"
EVIDENCE = {"title": "Photo", "category": "photo", "source": "Test", "body": "x"}  # body too short
# Route, a role that may use it, and form fields that the service refuses.
CLAIM_FORMS = [
    ("evidence", "maya.chen", EVIDENCE),
    ("transition", FIRST_ADJUSTER, {"target": "UNDER_REVIEW", "note": "short"}),
    ("decision", FIRST_ADJUSTER, {"decision": "DENIED", "reason": "short"}),
]
DRAFT_FORMS = [
    ("next-request", FIRST_ADJUSTER, {"line": "B1"}),
    ("next-request/no-such-run/approve", FIRST_ADJUSTER, {}),
    ("next-request/no-such-run/reject", FIRST_ADJUSTER, {"reason": "Already answered."}),
]
HOSTILE = [
    "%5C%5Cevil.example",
    "https:evil.example",
    "%2e%2e",
    f"{DRIVER_CLAIM}%3Fnotice=Approved",
    f"{DRIVER_CLAIM}%23fragment",
    f"{DRIVER_CLAIM}%0d%0aLocation:evil.example",
]
all_forms = pytest.mark.parametrize(
    ("action", "actor_id", "fields"), CLAIM_FORMS + DRAFT_FORMS, ids=lambda item: str(item)[:40]
)


def send(client, number, action, actor_id, fields):
    choose_role(client, actor_id)
    data = {"csrf": csrf_token(SECRET, actor_id)} | fields
    return client.post(f"/claims/{number}/{action}", data=data, follow_redirects=False)


@all_forms
def test_the_redirect_uses_the_stored_claim_number(
    app, client, monkeypatch, action, actor_id, fields
):
    """The stored number is made different here, so the URL text cannot pass for it."""
    repositories = app.state.repositories
    read = type(repositories).get_claim
    monkeypatch.setattr(
        type(repositories),
        "get_claim",
        lambda self, number: read(self, number) | {"claim_number": STORED},
    )

    def fail(*args, **kwargs):
        raise RuntimeError("review not stored")

    monkeypatch.setattr(review, "review_draft", fail)  # approve and reject: the error redirect
    response = send(client, DRIVER_CLAIM, action, actor_id, fields)
    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert (target.scheme, target.netloc, target.path) == ("", "", f"/claims/{STORED}")
    assert list(parse_qs(target.query)) == ["error"]


@all_forms
@pytest.mark.parametrize("number", HOSTILE)
def test_url_text_that_is_no_claim_never_becomes_a_redirect(
    app, client, number, action, actor_id, fields
):
    path = app.state.settings.database_path
    before = business_tables(path)
    response = send(client, number, action, actor_id, fields)
    assert response.status_code in {403, 404}
    assert "location" not in response.headers
    assert business_tables(path) == before


@pytest.mark.parametrize(
    ("action", "actor_id", "fields"), CLAIM_FORMS, ids=lambda item: str(item)[:40]
)
def test_an_unknown_claim_still_ends_on_the_not_found_answer(client, action, actor_id, fields):
    response = send(client, "JVM-CL-999999", action, actor_id, fields)
    assert response.status_code == 404
    assert response.text == client.get("/claims/JVM-CL-999999").text
    assert "Claim not found." in response.text


def test_a_saved_evidence_record_still_returns_to_its_claim(client):
    fields = EVIDENCE | {"body": "The photo shows the damaged fence from the garden side."}
    response = send(client, DRIVER_CLAIM, "evidence", "maya.chen", fields)
    assert response.status_code == 303
    assert (
        response.headers["location"] == f"/claims/{DRIVER_CLAIM}?notice=Evidence%20record%20added."
    )
