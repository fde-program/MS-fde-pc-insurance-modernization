"""Trainer review: phone numbers and email addresses are scrubbed before the model.

Contact details are not claim fields, so the value-based scrubber never knew them.
Anyone can type them into the claim summary (web form or FNOL v1 lossDesc) or an
evidence record. They are caught by shape. All values are synthetic (555-01xx
numbers and example.test addresses).
"""

from __future__ import annotations

import pytest

from app.db import connect
from app.modernization.claim_brief_model import (
    EMAIL_RE,
    PHONE_RE,
    build_model_input,
    check_response,
)
from tests.test_claim_brief_guard import response
from tests.test_claim_brief_privacy import payload, sent

PHONES = [
    "555-555-0142",
    "555.555.0142",
    "555 555 0142",
    "(555) 555-0142",
    "(555)555-0142",
    "+1 555 555 0142",
    "+1-555-555-0142",
    "1-555-555-0142",
    "+44 20 7946 0958",
    "+44 (0)20 7946 0958",
]
EMAILS = [
    "riley.north@example.test",
    "RILEY_NORTH+claims@mail.example.test",
    "adjuster-7@sub.example.test",
]
# Shapes that occur in claim text and must not be scrubbed or rejected.
NOT_CONTACT = [
    "2026-03-01",
    "2026-10-31.1",
    "$365,000",
    "$4,800.00",
    "365000",
    "5550142",
    "5555550142",
    "AS400-771203",
    "JVM-CL-260014",
    "14:30",
    "3 days",
    "1-2 weeks",
    "E1, E2",
]


@pytest.mark.parametrize("value", PHONES)
def test_phone_shapes_are_found(value):
    assert PHONE_RE.fullmatch(value), value


@pytest.mark.parametrize("value", EMAILS)
def test_email_shapes_are_found(value):
    assert EMAIL_RE.fullmatch(value), value


@pytest.mark.parametrize("value", NOT_CONTACT)
def test_ordinary_claim_values_are_not_contact_details(value):
    assert not PHONE_RE.search(value), value
    assert not EMAIL_RE.search(value), value


def _set_summary(app, value: str) -> None:
    with connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE claims SET summary = ? WHERE claim_number = 'JVM-CL-260014'", (value,)
        )


def test_contact_details_in_the_summary_never_reach_the_model(app):
    _set_summary(app, f"Call {PHONES[3]} or {PHONES[8]}, or write to {EMAILS[0]}.")
    brief_input = build_model_input(app.state.repositories.get_claim("JVM-CL-260014"))
    request_text = sent(brief_input)
    for value in (PHONES[3], PHONES[8], EMAILS[0], "riley.north", "7946"):
        assert value.lower() not in request_text.lower(), value
    summary = payload(brief_input)["claim"]["summary"]
    assert summary == "Call [phone] or [phone], or write to [email]."


def test_contact_details_in_evidence_never_reach_the_model(app):
    repositories = app.state.repositories
    app.state.evidence_service.add(
        actor=repositories.get_actor("eli.brooks"),
        claim_number="JVM-CL-260014",
        title=f"Callback {PHONES[0]}",
        category="statement",
        source=EMAILS[1],
        body=f"Contractor reachable on {PHONES[5]} or {EMAILS[2]}.",
    )
    brief_input = build_model_input(repositories.get_claim("JVM-CL-260014"))
    request_text = sent(brief_input).lower()
    for value in (PHONES[0], PHONES[5], EMAILS[1], EMAILS[2]):
        assert value.lower() not in request_text, value
    item = payload(brief_input)["evidence"][-1]
    assert (item["title"], item["source"]) == ("Callback [phone]", "[email]")
    assert item["body"] == "Contractor reachable on [phone] or [email]."


@pytest.mark.parametrize("claim_number", ["JVM-CL-250871", "JVM-CL-250902", "JVM-CL-260014",
                                          "JVM-CL-260015", "JVM-CL-260016"])  # fmt: skip
def test_seeded_claims_have_no_contact_shapes_to_scrub(app, claim_number):
    brief_input = build_model_input(app.state.repositories.get_claim(claim_number))
    assert "[phone]" not in brief_input.request.input_text
    assert "[email]" not in brief_input.request.input_text


@pytest.mark.parametrize("echo", [*PHONES[:3], PHONES[8], *EMAILS])
def test_a_reply_with_contact_details_is_withheld(app, echo):
    brief_input = build_model_input(app.state.repositories.get_claim("JVM-CL-250902"))
    result = check_response(response(evidence=f"Contact is {echo}."), brief_input)
    assert (result.accepted, result.rule) == (False, "private_echo")


def test_a_reply_with_ordinary_numbers_is_still_accepted(app):
    brief_input = build_model_input(app.state.repositories.get_claim("JVM-CL-250902"))
    result = check_response(response(evidence="E1 was added 3 days after the loss."), brief_input)
    assert result.accepted, result.rule
