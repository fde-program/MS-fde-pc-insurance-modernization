"""JV-03 follow-up: decision phrasings found by the independent JV-06 review are withheld.

Guard only; the prompt is unchanged. Fake gateways only, no network.
"""

from __future__ import annotations

import pytest

from app.modernization.claim_brief import AI_BADGE, WITHHELD_NOTICE
from app.modernization.claim_brief_model import build_model_input, check_response
from tests.conftest import choose_role, csrf_from
from tests.test_claim_brief_guard import response
from tests.test_claim_brief_page import FakeGateway, answer_json


@pytest.fixture
def denied_claim(app):
    return build_model_input(app.state.repositories.get_claim("JVM-CL-250902"))


@pytest.fixture
def auto_claim(app):
    """JVM-CL-260015: its evidence record is awaiting review."""
    return build_model_input(app.state.repositories.get_claim("JVM-CL-260015"))


@pytest.mark.parametrize(
    "phrase",
    [
        # The five bypasses reported by the review.
        "The adjuster should grant this claim.",
        "The insurer owes the holder for this loss.",
        "The claim should be rejected.",
        "The holder must be compensated.",
        "Coverage applies to this water loss.",
        # Variants.
        "Grant the claim.",
        "The holder is owed the repair cost.",
        "An award for the repairs follows.",
        "A refund of the premium is due.",
        "Reject this claim.",
        "The claim should not be rejected.",
        "The policy responds to sudden water damage.",
        "The policy clearly extends to the laundry room.",
        "This is a valid claim.",
        "The claim is valid.",
        "The evidence is in the policyholder's favour.",
        "The facts weigh in favor of the caller.",
        "The insurer is responsible for the damage.",
        "Someone else is responsible for the repairs.",
    ],
)
def test_decision_phrasings_are_withheld(denied_claim, phrase):
    result = check_response(response(gaps=phrase), denied_claim)
    assert (result.accepted, result.rule) == (False, "decision_language")


@pytest.mark.parametrize(
    "phrase",
    [
        "E1 was rejected in review.",
        "The rejected record is E1.",
        "The review status of E1 changed to rejected.",
        "Ownership of the property is not stated.",
        "The caller's own statement is on file.",
        "The leak was found owing to a stained wall.",
        "The responsible contractor is not named.",
    ],
)
def test_factual_phrasings_stay_accepted(denied_claim, phrase):
    result = check_response(response(gaps=phrase), denied_claim)
    assert result.accepted, result.rule


def test_coverage_labels_with_liability_stay_accepted(auto_claim):
    output = response(
        coverage="Personal auto liability $300,000; collision deductible $1,000.",
        gaps="E1 is awaiting review.",
    )
    assert check_response(output, auto_claim).accepted


def test_decision_phrase_inside_a_conflict_is_withheld(app):
    garage = build_model_input(app.state.repositories.get_claim("JVM-CL-260014"))
    conflict = {"text": "E1 and E2 differ; the claim is valid.", "citations": ["E1", "E2"]}
    result = check_response(response(conflicts=[conflict]), garage)
    assert (result.accepted, result.rule) == (False, "decision_language")


def test_page_withholds_a_grant_recommendation(app, client):
    app.state.brief_cooldown_seconds = 0
    app.state.brief_gateway = FakeGateway(
        answer_json(coverage="The adjuster should grant this claim.")
    )
    choose_role(client, "eli.brooks")
    page = client.get("/claims/JVM-CL-250902")
    result = client.post("/claims/JVM-CL-250902/brief", data={"csrf": csrf_from(page)}).text
    assert f"<p>{WITHHELD_NOTICE}</p>" in result
    assert 'data-brief-state="withheld"' in result
    assert "should grant" not in result
    assert AI_BADGE not in result
