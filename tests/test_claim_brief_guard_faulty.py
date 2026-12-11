"""Trainer review: "faulty" is descriptive and no longer withholds a brief.

Only that one word is allowed. Fault-finding forms and coverage words stay
decision language: a "covered patio" is still withheld, which fails safe.
"""

from __future__ import annotations

import pytest

from app.modernization.claim_brief_model import build_model_input, check_response
from tests.test_claim_brief_guard import response


@pytest.fixture
def denied_claim(app):
    return build_model_input(app.state.repositories.get_claim("JVM-CL-250902"))


@pytest.mark.parametrize(
    "text",
    [
        "E1 describes faulty wiring in the laundry area.",
        "E1 says a faulty valve was replaced.",
        "Faulty sealant is mentioned in E1.",
    ],
)
def test_faulty_as_a_description_is_accepted(denied_claim, text):
    result = check_response(response(evidence=text), denied_claim)
    assert result.accepted, result.rule


@pytest.mark.parametrize(
    "text",
    [
        "The insured is at fault.",
        "The contractor is AT FAULT for the leak.",
        "Fault lies with the plumber.",
        "E1 shows the faults of the tenant caused it.",
        "The owner faulted the contractor.",
        "The insured is faultless.",
        "E1 mentions a covered patio.",
        "The damage is covered.",
    ],
)
def test_fault_and_coverage_words_are_still_withheld(denied_claim, text):
    result = check_response(response(evidence=text), denied_claim)
    assert (result.accepted, result.rule) == (False, "decision_language")
