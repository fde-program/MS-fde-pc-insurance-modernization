"""Regression tests for CodeQL py/polynomial-redos in the amount check (policy_results).

The free-text question was searched with regular expressions; one of them,
``([a-z']+)[\\s-]+deductibles?\\b``, took quadratic time on a long run of letters. The
amount-intent words are now found by one pass over the question's words, and the
qualifier before "deductible" by walking back from each "deductible".

The original patterns are kept here only as the reference for the old behaviour, run on
short inputs.
"""

from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

import pytest

from app.modernization import policy_results as pr

_I = re.IGNORECASE
OLD_AMOUNT_TERMS = re.compile(
    r"\b(?:limits?|deductibles?|how much|amounts?|dollars?|caps?|maximum|max)\b|\$", _I
)
OLD_DEDUCTIBLE_WORD = re.compile(r"\bdeductibles?\b", _I)
OLD_LIMIT_INTENT = re.compile(
    r"\b(?:limits?|how much|amounts?|dollars?|caps?|maximum|max)\b|\$", _I
)
OLD_LIMIT_WORD = re.compile(r"\b(?:limits?|caps?|maximum|max)\b", _I)
OLD_QUALIFIER_BEFORE = re.compile(r"([a-z']+)[\s-]+deductibles?\b", _I)

CASES_FILE = Path(__file__).resolve().parents[1] / "training/evaluation/policy_cases.json"


def _new(question: str) -> tuple:
    words = pr._words(question)
    return (
        pr.asks_for_amount(question),
        any(w.text in pr._DEDUCTIBLE_WORDS for w in words),
        "$" in question
        or any(w.text in pr._LIMIT_INTENT_WORDS for w in words)
        or pr._has_how_much(question, words),
        pr._limit_word_spans(words),
        pr._qualifiers_before(question),
    )


def _old(question: str) -> tuple:
    return (
        bool(OLD_AMOUNT_TERMS.search(question)),
        bool(OLD_DEDUCTIBLE_WORD.search(question)),
        bool(OLD_LIMIT_INTENT.search(question)),
        [m.span() for m in OLD_LIMIT_WORD.finditer(question)],
        [m.group(1) for m in OLD_QUALIFIER_BEFORE.finditer(question)],
    )


@pytest.mark.parametrize(
    "question",
    [
        "What is my hail deductible?",
        "How much is the dwelling limit?",
        "how  much is covered",  # two spaces: not "how much"
        "HOW MUCH is the CAP on jewelry?",
        "Is there a $500 deductible for wind?",
        "Does mold affect my dwelling limit?",
        "Which losses are uninsured?",
        "What's the wind-hail deductible and the deductible for a flood?",
        "non-deductible items",
        "deductible deductibles",
        "hail deductible's amount",
        "limit2 maxim caps_ max",
        "\u017ftorm deductible \u0130 limit \u212aey",  # letters IGNORECASE folds to ASCII
        "",
    ],
)
def test_word_matching_matches_the_original_patterns(question):
    assert _new(question) == _old(question)


def test_every_evaluation_question_matches_the_original_patterns():
    data = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    assert len(cases) >= 40
    for case in cases:
        assert _new(case["question"]) == _old(case["question"]), case["id"]


def test_random_questions_match_the_original_patterns():
    pieces = [
        "limit", "LIMITS", "Deductible", "deductibles", "how much", "how  much", "$",
        "amount", "dollars", "cap", "max", "maximum", "hail", "flood", "'s", "x", " ",
        "  ", "-", " - ", "\t", "\n", "_", "1", "dwelling", "for", "on", "the",
        "\u0130", "\u0131", "\u017f", "\u212a", "\u00e9", "non-",
    ]  # fmt: skip
    rng = random.Random(20261218)  # noqa: S311 - seeded test data, not security
    for _ in range(3000):
        question = "".join(
            rng.choice(pieces) + rng.choice(["", " ", "-"]) for _ in range(rng.randint(0, 10))
        )
        assert _new(question) == _old(question), repr(question)


@pytest.mark.parametrize(
    "question",
    [
        "deductible " + "a" * 50_000,  # repeated letters (the quadratic case before)
        "a'" * 25_000 + "x deductible",
        "deductible" + " " * 50_000 + "limit",  # excessive whitespace
        "how" + " " * 50_000 + "much",
        "-" * 50_000 + "deductible",
        "hail deductible " * 3_000,
        "$" * 50_000,
    ],
    ids=["letters", "apostrophes", "spaces", "how-much-spaces", "dashes", "repeated", "dollars"],
)
def test_long_adversarial_questions_finish_quickly(question):
    started = time.perf_counter()
    pr.amount_types_for(question, "HO")
    pr.amount_types_for(question, "PA")
    # The original qualifier pattern took several seconds on 20,000 letters.
    assert time.perf_counter() - started < 2.0


def test_amount_types_are_unchanged_on_normal_questions():
    keys = lambda q, line: [t.key for t in pr.amount_types_for(q, line)]  # noqa: E731
    assert keys("What is my hail deductible?", "HO") != []
    assert keys("Which losses are uninsured?", "HO") == []
    assert keys("Is there a flood deductible?", "HO") == []  # unknown qualifier
    assert "all_perils_deductible" in keys("What is my deductible?", "HO")
