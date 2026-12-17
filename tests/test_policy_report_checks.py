"""T4 report checks: contractor baseline, payload leak check, decision text, latency.

Offline: a temporary seeded database and synthetic payload files; no vector cache,
no network, no credentials.
"""

from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_results import DECISION_NOTICE
from app.modernization.vector_cache import text_hash
from scripts.policy_eval import EvalError
from scripts.policy_ingest import build_boundary
from scripts.policy_report_checks import (
    _baseline_row,
    contractor_baseline,
    decision_hits,
    fixed_strings,
    payload_check,
    question_latency,
    scan,
)


@pytest.fixture(scope="module")
def catalog():
    return PolicyCatalog.load(Settings.from_env().policy_documents_dir)


def test_contractor_baseline_records_every_hit_and_the_tie():
    report = contractor_baseline()
    rows = {row["id"]: row for row in report["cases"]}
    assert set(rows) == {"rag-001", "rag-002", "rag-003"}
    assert report["pass_criterion"]
    assert all(hit["score"] > 0 for row in rows.values() for hit in row["hits"])
    # Spec finding D1: one case passes only because a tie is broken by evidence number.
    assert rows["rag-001"]["top_tie"] and rows["rag-001"]["passed"]
    assert report["passed_on_tie"] == 1


def test_baseline_row_fails_on_a_forbidden_hit_or_no_hit():
    case = {"id": "x", "claim_number": "C", "expected_evidence": ["E1"], "must_not_return": ["E9"]}
    assert _baseline_row(case, [("E1", 0.5), ("E2", 0.2)])["passed"]
    forbidden = _baseline_row(case, [("E1", 0.5), ("E9", 0.5)])
    assert not forbidden["passed"] and forbidden["forbidden_returned"] == ["E9"]
    assert forbidden["ties"] == [["E1", "E9"]]
    assert not _baseline_row(case, [])["passed"]
    assert not _baseline_row(case, [("E2", 0.5), ("E1", 0.4)])["passed"]


def test_decision_language_is_found_and_coverage_names_are_not():
    assert decision_hits("This claim is covered and payable.")
    assert decision_hits("We recommend you deny it.")
    assert not decision_hits("The liability limit is not stated in policy document D")
    assert not decision_hits("Found by the amount check: medical payments limit")
    assert decision_hits(DECISION_NOTICE) == ["policy applies"]


def test_every_fixed_panel_string_is_free_of_decision_language():
    result = scan(fixed_strings())
    assert result["hits"] == {}
    assert set(result["reviewed"]) == {DECISION_NOTICE}


def test_question_latency_counts_successful_live_calls_only():
    journal = [
        {"run": "r1", "owner": "eval", "outcome": "ok", "latency_ms": 400.0},
        {"run": "r1", "owner": "eval", "outcome": "throttled", "latency_ms": 9000.0},
        {"run": "r2", "owner": "eval", "outcome": "ok", "latency_ms": 600.0},
        {"run": "r1", "owner": "corpus", "outcome": "ok", "latency_ms": 1.0},
    ]
    result = question_latency(journal)
    assert result["successful_calls"] == 2
    assert result["not_ok_attempts"] == {"throttled": 1}
    assert (result["median_ms"], result["slowest_ms"]) == (500.0, 600.0)


def _write_payloads(folder, corpus, questions):
    for name, texts in (("corpus-payloads.txt", corpus), ("question-payloads.txt", questions)):
        lines = [f"{text_hash(t)}\t{json.dumps(t)}" for t in texts]
        (folder / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_payload_check_counts_leaks_and_uncaptured_calls(catalog, tmp_path):
    name = build_boundary(catalog).identities.names[0]
    clean = "Exclusions > Water damage\nsurface water"
    _write_payloads(tmp_path, [clean], [f"Is {name} covered for hail?", "hail on the roof"])
    journal = [
        {"hash": text_hash(clean), "outcome": "ok"},
        {"hash": "0" * 64, "outcome": "ok"},
        {"hash": "1" * 64, "outcome": "throttled"},
    ]
    result = payload_check(catalog, tmp_path, journal)
    assert (result["corpus_leaks"], result["question_leaks"]) == (0, 1)
    assert result["live_payloads_not_captured"] == 1
    assert result["documents_with_every_payload_captured"] == 0


def test_a_payload_that_does_not_match_its_hash_stops_the_check(catalog, tmp_path):
    (tmp_path / "corpus-payloads.txt").write_text(f'{"0" * 64}\t"text"\n', encoding="utf-8")
    (tmp_path / "question-payloads.txt").write_text("", encoding="utf-8")
    with pytest.raises(EvalError):
        payload_check(catalog, tmp_path, [])
