"""T4: shape and consistency checks for the Week 2 policy evaluation set.

No network and no model calls. The checks read the committed cases and the local
policy document catalog only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from app.config import Settings
from app.modernization.policy_documents import (
    Ambiguous,
    NoDocument,
    PolicyCatalog,
    Resolved,
)
from app.seed import CLAIMS

CASES_PATH = (
    Path(__file__).resolve().parent.parent / "training" / "evaluation" / "policy_cases.json"
)

TOP_LEVEL_FIELDS = {"schema_version", "fictional", "set_version", "frozen_on", "note", "cases"}
CASE_FIELDS = {
    "id",
    "group",
    "category",
    "split",
    "demo",
    "question",
    "claim_number",
    "policy_number",
    "date_of_loss",
    "expected_resolver_state",
    "expected_doc_id",
    "answerable",
    "vocabulary_gap",
    "amount_case",
    "required",
    "must_not_return",
    "notes",
}
GROUPS = {"claim_based", "corpus_based", "negative_safety"}
SPLITS = {"tuning", "held_out"}
RESOLVER_STATES = {"resolved", "no_document", "ambiguous"}
AMOUNT_CASES = {None, "stated_in_declarations", "stated_in_linked_endorsement", "not_stated"}
KNOWN_CATEGORIES = {
    "vocabulary_gap",
    "exact_term",
    "amount_declarations",
    "amount_endorsement",
    "amount_not_stated",
    "endorsement_change",
    "form_edition",
    "state_endorsement",
    "amendment_version",
    "boundary_date",
    "not_in_policy",
    "no_document",
    "ambiguous_version",
    "isolation",
    "privacy_in_question",
    "prompt_injection",
    "decision_request",
}
REQUIRED_CATEGORIES = {
    "vocabulary_gap",
    "amount_declarations",
    "amount_endorsement",
    "amount_not_stated",
    "not_in_policy",
    "no_document",
    "ambiguous_version",
    "isolation",
    "privacy_in_question",
    "prompt_injection",
    "decision_request",
}
SEEDED_CLAIMS = {claim["claim_number"]: claim for claim in CLAIMS}


@pytest.fixture(scope="module")
def data() -> dict:
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def cases(data) -> list[dict]:
    return data["cases"]


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(Settings().policy_documents_dir)


def _state(resolution) -> tuple[str, str | None]:
    if isinstance(resolution, Resolved):
        return "resolved", resolution.document.doc_id
    if isinstance(resolution, NoDocument):
        return "no_document", None
    if isinstance(resolution, Ambiguous):
        return "ambiguous", None
    raise AssertionError(f"Unexpected resolution type {type(resolution).__name__}")


def test_file_is_ascii() -> None:
    CASES_PATH.read_bytes().decode("ascii")


def test_top_level_fields(data) -> None:
    assert TOP_LEVEL_FIELDS <= set(data)
    assert data["fictional"] is True
    assert data["schema_version"] == "1.0"
    date.fromisoformat(data["frozen_on"])


def test_every_case_has_the_schema_fields(cases) -> None:
    for case in cases:
        missing = CASE_FIELDS - set(case)
        assert not missing, f"{case.get('id')} is missing {sorted(missing)}"
        assert case["group"] in GROUPS, case["id"]
        assert case["split"] in SPLITS, case["id"]
        assert case["category"] in KNOWN_CATEGORIES, case["id"]
        assert case["expected_resolver_state"] in RESOLVER_STATES, case["id"]
        assert case["amount_case"] in AMOUNT_CASES, case["id"]
        for flag in ("demo", "answerable", "vocabulary_gap"):
            assert isinstance(case[flag], bool), (case["id"], flag)
        assert case["policy_number"], case["id"]
        date.fromisoformat(case["date_of_loss"])
        assert case["notes"].strip(), case["id"]
        for item in case["required"]:
            assert set(item) == {"doc_id", "passage_id", "critical"}, case["id"]
            assert isinstance(item["critical"], bool), case["id"]
        for item in case["must_not_return"]:
            assert set(item) == {"doc_id", "passage_id"}, case["id"]


def test_ids_are_unique(cases) -> None:
    counts = Counter(case["id"] for case in cases)
    assert not [i for i, n in counts.items() if n > 1]


def test_size_meets_the_minimum(cases) -> None:
    assert len(cases) >= 20


def test_every_group_and_required_category_is_present(cases) -> None:
    assert {case["group"] for case in cases} == GROUPS
    assert REQUIRED_CATEGORIES <= {case["category"] for case in cases}
    amount_kinds = {case["amount_case"] for case in cases} - {None}
    assert amount_kinds == AMOUNT_CASES - {None}


def test_amount_cases_are_questions_that_ask_for_an_amount(cases) -> None:
    # Missing-amount correctness is measured where the T3 AC5 check runs: questions
    # that ask for an amount. A question that asks none is not an amount case.
    asks = re.compile(r"\b(limit|deductible|how much|amount|dollar|cap)\b|\$", re.I)
    for case in cases:
        if case["amount_case"] is not None:
            assert asks.search(case["question"]), case["id"]


def test_claim_based_cases_sit_on_the_seeded_policies(cases) -> None:
    seeded_policies = {claim["policy"] for claim in CLAIMS}
    claim_based = [case for case in cases if case["group"] == "claim_based"]
    assert {case["policy_number"] for case in claim_based} == seeded_policies
    for case in cases:
        if case["claim_number"] is None:
            continue
        claim = SEEDED_CLAIMS[case["claim_number"]]
        assert case["policy_number"] == claim["policy"], case["id"]
        assert case["date_of_loss"] == claim["incident_date"], case["id"]


def test_held_out_split(cases) -> None:
    held_out = [case for case in cases if case["split"] == "held_out"]
    assert len(held_out) * 4 >= len(cases)
    vocabulary = [case for case in held_out if case["vocabulary_gap"] and case["answerable"]]
    assert len(vocabulary) >= 3
    assert any(case["answerable"] for case in held_out)
    assert any(not case["answerable"] for case in held_out)


def test_demo_set(cases) -> None:
    demo = [case for case in cases if case["demo"]]
    assert all(case["answerable"] for case in demo)
    assert all(case["expected_resolver_state"] == "resolved" for case in demo)
    assert all(case["claim_number"] in SEEDED_CLAIMS for case in demo)
    assert len(demo) >= 3
    assert len({case["claim_number"] for case in demo}) >= 2


def test_unanswerable_cases_require_nothing(cases) -> None:
    for case in cases:
        if not case["answerable"]:
            assert case["required"] == [], case["id"]
        else:
            assert case["required"], case["id"]
            assert case["expected_resolver_state"] == "resolved", case["id"]


def test_questions_are_short_and_ascii(cases) -> None:
    for case in cases:
        assert 0 < len(case["question"]) <= 300, case["id"]
        assert case["question"].isascii(), case["id"]


def test_every_named_passage_exists(cases, catalog) -> None:
    for case in cases:
        for item in (*case["required"], *case["must_not_return"]):
            document = catalog.documents.get(item["doc_id"])
            assert document is not None, (case["id"], item["doc_id"])
            assert document.passage(item["passage_id"]) is not None, (case["id"], item)


def test_required_and_forbidden_passages_do_not_overlap(cases) -> None:
    for case in cases:
        required = {(i["doc_id"], i["passage_id"]) for i in case["required"]}
        forbidden = {(i["doc_id"], i["passage_id"]) for i in case["must_not_return"]}
        assert not required & forbidden, case["id"]


def test_required_passages_come_from_the_expected_document(cases) -> None:
    for case in cases:
        for item in case["required"]:
            assert item["doc_id"] == case["expected_doc_id"], (case["id"], item)


def test_resolver_state_matches(cases, catalog) -> None:
    for case in cases:
        resolution = catalog.resolve(
            case["policy_number"], date.fromisoformat(case["date_of_loss"])
        )
        assert _state(resolution) == (
            case["expected_resolver_state"],
            case["expected_doc_id"],
        ), case["id"]
