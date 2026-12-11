"""JV-03 follow-up (Final Codex Review): explicit currency amounts are checked at any size.

The small-number exemption (under 100) remains only for numbers that are not money,
such as counts, days and times.
"""

from __future__ import annotations

import pytest

from app.modernization.claim_brief_model import build_model_input, check_response
from tests.test_claim_brief_guard import response


@pytest.fixture
def denied_claim(app):
    """JVM-CL-250902: dwelling and deductible not migrated; no amount on record."""
    return build_model_input(app.state.repositories.get_claim("JVM-CL-250902"))


@pytest.fixture
def approved_claim(app):
    """JVM-CL-250871: deductible $1,500; evidence quotes a $5,625 estimate."""
    return build_model_input(app.state.repositories.get_claim("JVM-CL-250871"))


@pytest.mark.parametrize(
    "invented",
    [
        "The deductible is $99.",
        "The deductible is $0.",
        "A $5 fee applies to the file.",
        "The deductible is US$50.",
        "The deductible is USD 75.",
        "The deductible is 99 dollars.",
        "The deductible is $1.50.",
    ],
)
def test_invented_small_currency_amounts_are_withheld(denied_claim, invented):
    result = check_response(response(coverage=invented), denied_claim)
    assert (result.accepted, result.rule) == (False, "unknown_amount")


def test_a_currency_amount_near_a_real_one_is_withheld(approved_claim):
    output = response(coverage="The all perils deductible is $1,499.", evidence_cites=("E1",))
    assert check_response(output, approved_claim).rule == "unknown_amount"


@pytest.mark.parametrize(
    "text",
    [
        "The all perils deductible is $1,500.",
        "The all perils deductible is 1,500 dollars.",
        "E2 estimates $5,625 before the deductible.",
        "E2 estimates $5,625.00 before the deductible.",
    ],
)
def test_currency_amounts_in_the_facts_are_accepted(approved_claim, text):
    result = check_response(response(coverage=text, evidence_cites=("E1",)), approved_claim)
    assert result.accepted, result.rule


@pytest.mark.parametrize(
    "text",
    [
        "E1 notes 2 shingle courses are bruised.",
        "1 of 1 records is verified.",
        "The wind began after 14:00.",
        "Review within 30 days.",
    ],
)
def test_small_numbers_that_are_not_money_stay_exempt(denied_claim, text):
    result = check_response(response(gaps=text), denied_claim)
    assert result.accepted, result.rule
