"""Final review M05/M06: the evidence appendix's post-hoc rank metrics. Offline, no files."""

from __future__ import annotations

import pytest

from scripts.policy_eval_appendix import post_hoc, rank_metrics

CASE = {
    "expected_doc_id": "D",
    "required": [{"doc_id": "D", "passage_id": "a"}, {"doc_id": "D", "passage_id": "b"}],
}


def _row(case_id: str, ranked: list[str], *, answerable: bool = True) -> dict:
    return {"id": case_id, "resolved": True, "answerable": answerable, "ranked": ranked}


def test_rank_metrics_use_the_first_required_passage():
    assert rank_metrics(_row("x", ["a", "z"]), CASE) == {
        "hit1": True,
        "rr": 1.0,
        "found": 1,
        "ranked": 2,
    }
    second = rank_metrics(_row("x", ["z", "b", "a"]), CASE)
    assert (second["hit1"], second["rr"], second["found"]) == (False, 0.5, 2)
    empty = rank_metrics(_row("x", []), CASE)
    assert (empty["hit1"], empty["rr"], empty["found"]) == (False, 0.0, 0)


def test_post_hoc_precision_variants_and_mrr():
    cases = {"x": CASE, "y": CASE, "n": CASE}
    rows = [
        _row("x", ["a"]),  # 1 of 1 returned
        _row("y", ["z", "z2", "z3", "b"]),  # 1 of 4 returned, first at rank 4
        _row("n", ["a"], answerable=False),  # unanswerable: not counted
    ]
    result = post_hoc(rows, cases)
    assert result["n"] == 2
    assert result["hit1"] == pytest.approx(0.5)
    assert result["mrr"] == pytest.approx((1 + 0.25) / 2)
    assert result["micro_precision"] == pytest.approx(2 / 5)
    assert result["precision_fixed_k"] == pytest.approx((1 / 5 + 1 / 5) / 2)
