"""JV-03 follow-up: the incident date is scrubbed before it reaches the model.

The web first-notice form accepts the incident date as free text, and the claim
service checks only that it is present and sorts between the policy dates. A
value such as "2026-03-01 Avery Holloway" can therefore be stored.
"""

from __future__ import annotations

from app.db import connect
from app.modernization.claim_brief_model import build_model_input
from tests.test_claim_brief_privacy import INJECTED, payload, sent


def _set_incident_date(app, value: str) -> None:
    with connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE claims SET incident_date = ? WHERE claim_number = 'JVM-CL-260014'",
            (value,),
        )


def test_private_text_in_the_incident_date_never_reaches_the_model(app):
    _set_incident_date(app, "2026-03-01 " + " ".join(INJECTED))
    brief_input = build_model_input(app.state.repositories.get_claim("JVM-CL-260014"))
    request_text = sent(brief_input)
    for value in INJECTED:
        assert value.lower() not in request_text.lower(), value
    incident_date = payload(brief_input)["claim"]["incident_date"]
    assert incident_date.startswith("2026-03-01")
    for placeholder in ("[policyholder]", "[address]", "[case reference]", "[record number]"):
        assert placeholder in incident_date, placeholder


def test_an_ordinary_incident_date_is_sent_unchanged(app):
    claim = app.state.repositories.get_claim("JVM-CL-260014")
    brief_input = build_model_input(claim)
    assert payload(brief_input)["claim"]["incident_date"] == claim["incident_date"]
