"""T3 AC5: missing amounts are checked in the resolved document, never inferred from retrieval.

Retrieval is faked to return nothing, so every amount shown here was found by the check.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.modernization.policy_documents import PolicyCatalog, Resolved
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_results import (
    AMOUNT_CHECK_LABEL,
    DOCUMENT_LABEL,
    MISSING_STATEMENT,
    NOT_MIGRATED_LABEL,
    amount_types_for,
    build_panel,
    check_amount,
)
from app.modernization.policy_retrieval import SearchResult
from tests.policy_panel_support import DOCS, copy_documents

HAIL_DOC = "JVM-DOC-HO-36699-2026"
GEN1_NOT_MIGRATED = {"covLines": [{"cd": "DWEL", "lim": 0}], "dedAmt": 0, "schemaVersion": 1}
GEN2 = {"deductible": 1500, "dwelling": 365000, "other_structures": 36500, "schema_version": 2}


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(DOCS)


def _resolved(catalog, doc_id: str) -> Resolved:
    return Resolved(catalog.documents[doc_id], reason="test")


def _nothing_found(doc_id: str) -> SearchResult:
    return SearchResult("no_match", doc_id, "hybrid", message="none")


def _panel(catalog, doc_id, question, snapshot=GEN2, claim="JVM-CL-260016"):
    resolution = _resolved(catalog, doc_id)
    panel, checks = build_panel(
        claim_number=claim,
        resolution=resolution,
        snapshot=snapshot,
        question=question,
        result=_nothing_found(doc_id),
        boundary=default_boundary(catalog),
    )
    return panel, checks


def _shown(panel) -> dict[str, object]:
    return {item.passage.passage_id: item for item in panel.passages}


# Identifying the amount type ------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "types"),
    [
        ("What is the dwelling limit?", ["dwelling"]),
        ("How much is Coverage B other structures?", ["other_structures"]),
        ("Is there a separate windstorm or hail deductible?", ["wind_hail_deductible"]),
        ("what's the hail deductible", ["wind_hail_deductible"]),
        ("What is the all perils deductible?", ["all_perils_deductible"]),
        ("collision deductible amount", ["collision_deductible"]),
        ("other than collision deductible", ["other_than_collision_deductible"]),
        ("What is the earthquake deductible?", ["earthquake_deductible"]),
        ("liability limit for the dog bite", ["liability"]),
        ("What is my deductible?", []),  # no line of business given: nothing to check
        ("How much will they pay?", []),
        ("Is hail damage to the roof covered?", []),  # not an amount question
    ],
)
def test_amount_types_come_from_a_fixed_term_map(question, types):
    assert [t.key for t in amount_types_for(question)] == types


# Found, not missing ------------------------------------------------------------------


def test_wind_hail_deductible_is_found_with_its_endorsement_when_retrieval_misses(catalog):
    panel, checks = _panel(catalog, HAIL_DOC, "What is the windstorm or hail deductible?")
    assert [c.missing for c in checks] == [False]
    shown = _shown(panel)
    row = shown["deductibles-2"]
    assert row.passage.body.startswith("Windstorm or hail: $")
    assert row.role == "amount_check"
    assert row.label == AMOUNT_CHECK_LABEL.format(amount="windstorm or hail deductible")
    assert row.amount_label == DOCUMENT_LABEL
    endorsement = shown["endorsements-attached-1"]
    assert endorsement.role == "related"
    assert endorsement.label == "Endorsement JV-HO 312 applies to this deductible line"
    assert panel.missing == ()


def test_wind_hail_amount_stated_only_in_the_endorsement_is_found_through_the_link(tmp_path):
    def move_amount(name: str, text: str) -> str:
        text = text.replace("- Windstorm or hail: $5,250\n", "")
        return text.replace(
            "subject to the windstorm or hail deductible shown,",
            "subject to a windstorm or hail deductible of $5,250,",
        )

    folder = copy_documents(tmp_path, (f"{HAIL_DOC}.md",), move_amount)
    catalog = PolicyCatalog.load(folder)
    document = catalog.documents[HAIL_DOC]
    assert not any(p.body.startswith("Windstorm or hail:") for p in document.passages)
    panel, checks = _panel(catalog, HAIL_DOC, "What is the hail deductible?")
    assert [c.missing for c in checks] == [False]
    found = [item for item in panel.passages if item.role == "amount_check"]
    assert [item.passage.body.split(":")[0] for item in found] == [
        "JV-HO 312 (01/24) Windstorm or Hail Deductible"
    ]
    assert found[0].amount_label == DOCUMENT_LABEL
    assert panel.missing == ()


def test_dwelling_limit_on_a_not_migrated_claim_is_found_and_labelled(catalog):
    panel, checks = _panel(
        catalog,
        "JVM-DOC-HO-19307-2025",
        "What is the dwelling limit?",
        snapshot=GEN1_NOT_MIGRATED,
        claim="JVM-CL-250902",
    )
    assert [c.missing for c in checks] == [False]
    row = _shown(panel)["coverages-1"]
    assert row.passage.body == "A. Dwelling: $365,000"
    assert row.amount_label == NOT_MIGRATED_LABEL and row.not_migrated
    assert row.citation.startswith(
        "/claims/JVM-CL-250902/policy-documents/JVM-DOC-HO-19307-2025/passages/coverages-1"
    )


def test_deductible_on_a_not_migrated_claim_is_found_and_labelled(catalog):
    panel, _ = _panel(
        catalog,
        "JVM-DOC-HO-19307-2025",
        "What is the all perils deductible?",
        snapshot=GEN1_NOT_MIGRATED,
        claim="JVM-CL-250902",
    )
    row = _shown(panel)["deductibles-1"]
    assert row.passage.body == "All perils: $1,500"
    assert row.amount_label == NOT_MIGRATED_LABEL


@pytest.mark.parametrize(
    "question",
    [
        "What is the dwelling limit?",
        "What is the all perils deductible?",
        "How much is the other structures limit?",
        "personal property limit",
    ],
)
def test_empty_retrieval_never_calls_a_declared_amount_missing(catalog, question):
    panel, checks = _panel(catalog, "JVM-DOC-HO-19307-2025", question)
    assert checks and not any(c.missing for c in checks)
    assert panel.missing == ()
    assert any(item.role == "amount_check" and item.amount_label for item in panel.passages)


def test_a_provision_that_states_the_amount_counts(catalog):
    # JV-HO 54 states the earthquake deductible as a share of the Coverage A limit.
    document_id = "JVM-DOC-HO-30682-2023"
    panel, checks = _panel(catalog, document_id, "What is the earthquake deductible?")
    assert [c.missing for c in checks] == [False]
    found = [item for item in panel.passages if item.role == "amount_check"]
    assert any("10% of the Coverage A limit" in item.passage.body for item in found)
    # A provision that only refers to the Coverage A limit never counts as the limit.
    assert not any(c.amount.key == "dwelling" for c in checks)


# Missing ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "amount"),
    [
        ("What is the windstorm or hail deductible?", "windstorm or hail deductible"),
        ("What is the earthquake deductible?", "earthquake deductible"),
    ],
)
def test_an_undeclared_amount_type_produces_the_missing_statement(catalog, question, amount):
    doc_id = "JVM-DOC-HO-19307-2025"
    panel, checks = _panel(catalog, doc_id, question)
    assert [c.missing for c in checks] == [True]
    assert [m.statement for m in panel.missing] == [
        MISSING_STATEMENT.format(amount=amount, doc_id=doc_id)
    ]
    # The statement links to the declarations it checked.
    assert panel.missing[0].checked_url.startswith(
        f"/claims/JVM-CL-260016/policy-documents/{doc_id}/passages/deductibles-1"
    )


def test_an_unidentified_amount_type_is_never_called_missing(catalog):
    for doc_id, question in (
        ("JVM-DOC-HO-19307-2025", "How much will they pay?"),
        ("JVM-DOC-HO-19307-2025", "what's the cap"),
        ("JVM-DOC-PA-18732-2026", "What is my deductible?"),  # collision or other: unclear
    ):
        panel, checks = _panel(catalog, doc_id, question)
        assert checks == () and panel.missing == ()


def test_an_unqualified_deductible_on_a_homeowners_policy_is_the_all_perils_one(catalog):
    panel, checks = _panel(catalog, "JVM-DOC-HO-19307-2025", "What is my deductible?")
    assert [c.amount.key for c in checks] == ["all_perils_deductible"]
    assert panel.missing == () and "deductibles-1" in _shown(panel)


def test_the_check_reads_only_the_resolved_document(catalog):
    # JVM-HO-36699 declares a windstorm or hail deductible; JVM-HO-19307 does not.
    hail = check_amount(
        catalog.documents[HAIL_DOC].passages, amount_types_for("hail deductible")[0]
    )
    plain = check_amount(
        catalog.documents["JVM-DOC-HO-19307-2025"].passages,
        amount_types_for("hail deductible")[0],
    )
    assert not hail.missing and plain.missing
    assert {p.doc_id for p in hail.found} == {HAIL_DOC}


def test_auto_deductibles_are_typed_and_found(catalog):
    resolution = catalog.resolve("JVM-PA-18732", date(2026, 10, 26))
    assert isinstance(resolution, Resolved)
    snapshot = {
        "collision_deductible": 1000,
        "personal_auto_liability": 300000,
        "schema_version": 2,
    }
    panel, checks = build_panel(
        claim_number="JVM-CL-260015",
        resolution=resolution,
        snapshot=snapshot,
        question="What is the collision deductible?",
        result=_nothing_found(resolution.document.doc_id),
        boundary=default_boundary(catalog),
    )
    assert [c.missing for c in checks] == [False]
    found = [item.passage.body for item in panel.passages if item.role == "amount_check"]
    assert found == ["D. Collision deductible: $1,000"]


# Review B01-B05: tuning amount cases with retrieval faked to return nothing -----------

TUNING_AMOUNT_CASES = [
    # (case, document, expected found passages, expected missing amount types)
    ("pc-006", "JVM-DOC-PA-18732-2026", {"coverages-4"}, []),
    ("pc-008", "JVM-DOC-HO-19307-2025", {"coverages-1", "deductibles-1"}, []),
    ("pc-009", "JVM-DOC-HO-19307-2025", set(), ["mold limit"]),
    ("pc-011", "JVM-DOC-HO-17254-2024", {"deductibles-1"}, ["windstorm or hail deductible"]),
    ("pc-015", "JVM-DOC-HO-36699-2026", {"deductibles-2"}, []),
    ("pc-016", "JVM-DOC-HO-30682-2024", {"deductibles-2"}, []),
    ("pc-018", "JVM-DOC-HO-30682-2024", {"endorsements-attached-3"}, []),
    ("pc-023", "JVM-DOC-HO-36699-2026", {"deductibles-1"}, []),
    ("pc-024", "JVM-DOC-HO-20481-2026", {"coverages-1"}, []),
    ("pc-025", "JVM-DOC-HO-20481-2026-A1", {"coverages-1"}, []),
    ("pc-036", "JVM-DOC-HO-17254-2024", {"deductibles-1"}, ["windstorm or hail deductible"]),
    ("pc-037", "JVM-DOC-HO-20481-2026", {"coverages-1"}, []),
    ("pc-039", "JVM-DOC-PA-18732-2026", {"coverages-4"}, []),
]


@pytest.fixture(scope="module")
def cases() -> dict[str, dict]:
    import json

    from app.config import PROJECT_ROOT

    path = PROJECT_ROOT / "training" / "evaluation" / "policy_cases.json"
    return {c["id"]: c for c in json.loads(path.read_text(encoding="utf-8"))["cases"]}


@pytest.mark.parametrize(("case_id", "doc_id", "found", "missing"), TUNING_AMOUNT_CASES)
def test_tuning_amount_cases_with_empty_retrieval(catalog, cases, case_id, doc_id, found, missing):
    case = cases[case_id]
    assert case["split"] == "tuning" and case["expected_doc_id"] == doc_id
    panel, _ = _panel(catalog, doc_id, case["question"])
    shown = {item.passage.passage_id for item in panel.passages if item.role == "amount_check"}
    assert shown == found
    assert [m.statement for m in panel.missing] == [
        MISSING_STATEMENT.format(amount=amount, doc_id=doc_id) for amount in missing
    ]
    # B04: found passages make a results panel, never "no matching passage".
    if found:
        assert panel.state == "results" and panel.message == ""


def test_a_separate_deductible_not_stated_shows_the_general_one(catalog):
    panel, _ = _panel(catalog, "JVM-DOC-HO-17254-2024", "What is my deductible for the hail?")
    item = _shown(panel)["deductibles-1"]
    assert item.label == (
        "Found by the amount check: all-perils deductible "
        "(no separate windstorm or hail deductible is stated)"
    )


@pytest.mark.parametrize(
    "question",
    [
        "Which losses are uninsured?",
        "Is uninsured water damage excluded?",
        "Am I liable if the dog bites a visitor?",
        "What does personal liability cover?",
        "Is the shed covered under other structures?",
        "Which exclusions apply to mold?",
    ],
)
def test_ordinary_questions_are_not_amount_questions(catalog, question):
    panel, checks = _panel(catalog, "JVM-DOC-HO-19307-2025", question)
    assert checks == () and panel.missing == ()


def test_several_amount_types_in_one_question(catalog):
    question = "What is the dwelling limit and the all perils deductible?"
    _, checks = _panel(catalog, "JVM-DOC-HO-19307-2025", question)
    assert [c.amount.key for c in checks] == ["dwelling", "all_perils_deductible"]


def test_types_of_another_line_of_business_are_not_checked(catalog):
    _, checks = _panel(catalog, "JVM-DOC-HO-19307-2025", "uninsured motorists limit?")
    assert checks == ()
    _, checks = _panel(catalog, "JVM-DOC-PA-18732-2026", "What is the dwelling limit?")
    assert checks == ()
