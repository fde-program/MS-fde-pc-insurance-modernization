"""T4 harness: offline, fake embeddings, a small synthetic fixture. No network."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import Settings
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_privacy import MAX_RAW_QUESTION_CHARS, default_boundary
from app.modernization.policy_results import MissingAmount, PanelPassage, PolicyPanel
from app.modernization.policy_retrieval import CACHE_KEY, ConfigNotFrozenError
from app.modernization.vector_cache import (
    CORPUS,
    EVAL,
    CacheKeyMismatchError,
    VectorCache,
    text_hash,
)
from app.seed import CLAIMS
from scripts import policy_eval as pe
from scripts.policy_ingest import embed_missing
from tests.policy_fakes import FakeEmbedder

CLAIM = "JVM-CL-260015"
POLICY = "JVM-PA-18732"
DOC = "JVM-DOC-PA-18732-2026"
DATE = next(c["incident_date"] for c in CLAIMS if c["claim_number"] == CLAIM)
DEDUCTIBLE_ROW = "coverages-4"  # the collision deductible line, which states an amount


def _case(case_id: str, question: str, *, answerable: bool, required=(), split="tuning", **extra):
    return {
        "id": case_id,
        "group": "claim_based",
        "category": "exact_term",
        "split": split,
        "question": question,
        "claim_number": CLAIM,
        "policy_number": POLICY,
        "date_of_loss": DATE,
        "expected_resolver_state": "resolved",
        "expected_doc_id": DOC,
        "answerable": answerable,
        "vocabulary_gap": False,
        "amount_case": None,
        "required": [{"doc_id": DOC, "passage_id": p, "critical": True} for p in required],
        "must_not_return": [{"doc_id": "JVM-DOC-PA-21040-2026", "passage_id": "coverages-4"}],
        **extra,
    }


CASES = (
    _case(
        "t-1",
        "What counts as a collision for my car?",
        answerable=True,
        required=("coverage-for-damage-to-your-auto-2",),
        vocabulary_gap=True,  # flagged, though its category is not vocabulary_gap
    ),
    _case("t-2", "Is there anything about a cracked windshield?", answerable=False),
)
HELD = _case("h-1", "HELD OUT TEXT never read in tuning", answerable=False, split="held_out")


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(Settings().policy_documents_dir)


def _cache(tmp_path: Path, catalog, *, questions=True, passages=True) -> VectorCache:
    boundary = default_boundary(catalog)
    cache = VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)
    if passages:
        texts = {}
        for p in catalog.documents[DOC].passages:
            out = boundary.passage_input(p)
            if out.text:
                texts[text_hash(out.text)] = out.text
        embed_missing(texts, cache, FakeEmbedder(), CORPUS)
    if questions:
        texts = {}
        for case in CASES:
            out = boundary.question_input(case["question"])
            if out.text:
                texts[text_hash(out.text)] = out.text
        embed_missing(texts, cache, FakeEmbedder(), EVAL)
    return cache


def _context(cache, catalog) -> pe.Context:
    ctx = pe.build_context(Settings(), cache)
    ctx.catalog = catalog
    return ctx


def _write_cases(tmp_path: Path) -> Path:
    path = tmp_path / "cases.json"
    data = {"set_version": "test", "cases": [*CASES, HELD]}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# Data and held-out isolation ----------------------------------------------------


def test_tuning_load_drops_held_out_cases(tmp_path) -> None:
    case_set = pe.load_cases(_write_cases(tmp_path), "tuning")
    assert [c["id"] for c in case_set.cases] == ["t-1", "t-2"]
    assert "HELD OUT" not in json.dumps(case_set.cases)


def test_amount_truth_is_the_pre_tuning_t3_table() -> None:
    from tests.test_policy_missing_amounts import TUNING_AMOUNT_CASES

    expected = {
        cid: {"doc_id": doc, "found": sorted(found), "missing": list(missing)}
        for cid, doc, found, missing in TUNING_AMOUNT_CASES
    }
    truth = pe.load_amount_truth()
    assert {cid: {k: v for k, v in e.items() if k != "labels"} for cid, e in truth.items()} == (
        expected
    )
    # Every found passage has exactly one expected label from the allowed set.
    for entry in truth.values():
        assert set(entry["labels"]) == set(entry["found"])
        assert set(entry["labels"].values()) <= set(pe.AMOUNT_LABELS)
    unmigrated = {"coverages-1": "not_migrated", "deductibles-1": "not_migrated"}
    assert truth["pc-008"]["labels"] == unmigrated


def test_corpus_hash_covers_every_document(tmp_path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.md").write_text("one", encoding="utf-8")
    (tmp_path / "sub" / "b.md").write_text("two", encoding="utf-8")
    before = pe.corpus_sha256(tmp_path)
    (tmp_path / "sub" / "b.md").write_text("two!", encoding="utf-8")
    assert pe.corpus_sha256(tmp_path) != before
    (tmp_path / "sub" / "b.md").write_text("two", encoding="utf-8")
    assert pe.corpus_sha256(tmp_path) == before
    (tmp_path / "sub" / "b.md").rename(tmp_path / "b.md")  # same bytes, other place
    assert pe.corpus_sha256(tmp_path) != before
    with pytest.raises(pe.EvalError, match="no policy documents"):
        pe.corpus_sha256(tmp_path / "sub")


# Freeze guard -------------------------------------------------------------------


class FakeGit:
    def __init__(self, *, changes=(), dirty=False, config_commits=1, truth="after_freeze"):
        self.changes, self.dirty, self.commits = list(changes), dirty, config_commits
        self.truth = truth

    def truth_state(self, commit: str) -> str:
        return self.truth

    def pipeline_changes(self, commit: str) -> list[str]:
        return self.changes

    def config_dirty(self) -> bool:
        return self.dirty

    def config_commits_since(self, commit: str) -> int:
        return self.commits


def _frozen(tmp_path: Path, sha: str, **overrides) -> Path:
    config = tmp_path / "config.json"
    data = {
        "status": "frozen",
        "k": 5,
        "bm25_threshold": 3.6,
        "dense_threshold": 0.29,
        "rrf_k": 60,
        "baseline_bm25_threshold": 0.6,
        "baseline_dense_threshold": -1.0,
        "keyword_bm25_threshold": 0.6,
        "cache_key": CACHE_KEY.as_dict(),
        "frozen_on": "2026-12-18",
        "cases_sha256": sha,
        "corpus_sha256": "corpus",
        "pipeline_commit": "abc123",
        **overrides,
    }
    config.write_text(json.dumps(data), encoding="utf-8")
    return config


def test_held_out_refused_without_frozen_config(tmp_path) -> None:
    config = _frozen(tmp_path, "sha", status="draft")
    with pytest.raises(ConfigNotFrozenError):
        pe.require_held_out("sha", config, FakeGit(), corpus="corpus")
    other_key = {**CACHE_KEY.as_dict(), "index_version": "other"}
    with pytest.raises(ConfigNotFrozenError):
        pe.require_held_out(
            "sha", _frozen(tmp_path, "sha", cache_key=other_key), FakeGit(), corpus="corpus"
        )


@pytest.mark.parametrize(
    ("overrides", "git", "message"),
    [
        ({"rrf_k": 30}, FakeGit(), "RRF constant"),
        ({"baseline_bm25_threshold": None}, FakeGit(), "baseline_bm25_threshold"),
        ({"keyword_bm25_threshold": None}, FakeGit(), "keyword_bm25_threshold"),
        ({"cases_sha256": "other"}, FakeGit(), "case file differs"),
        ({"pipeline_commit": ""}, FakeGit(), "no pipeline commit"),
        ({}, FakeGit(changes=["app/x.py"]), "pipeline files changed"),
        ({}, FakeGit(dirty=True), "uncommitted changes"),
        ({}, FakeGit(config_commits=2), "exactly one freeze commit"),
        ({}, FakeGit(config_commits=0), "exactly one freeze commit"),
        ({"corpus_sha256": "other"}, FakeGit(), "policy corpus differs"),
        ({}, FakeGit(truth="uncommitted"), "amount truth is not ready .uncommitted"),
        ({}, FakeGit(truth="before_freeze"), "amount truth is not ready .before_freeze"),
        ({}, FakeGit(truth="absent"), "amount truth is not ready .absent"),
    ],
)
def test_held_out_guard_refusals(tmp_path, overrides, git, message) -> None:
    with pytest.raises(pe.EvalError, match=message):
        pe.require_held_out("sha", _frozen(tmp_path, "sha", **overrides), git, corpus="corpus")


def test_held_out_guard_accepts_a_clean_freeze(tmp_path) -> None:
    config, raw = pe.require_held_out("sha", _frozen(tmp_path, "sha"), FakeGit(), corpus="corpus")
    assert (config.k, config.bm25_threshold, config.dense_threshold) == (5, 3.6, 0.29)
    assert raw["baseline_bm25_threshold"] == 0.6
    # The template step runs before the truth exists.
    git = FakeGit(truth="absent")
    pe.require_held_out("sha", _frozen(tmp_path, "sha"), git, corpus="corpus", need_truth=False)


def test_amount_truth_template_has_no_question_text() -> None:
    held = (
        _case("h-1", "SECRET QUESTION", answerable=True, amount_case="not_stated"),
        _case("h-2", "OTHER QUESTION", answerable=False),
    )
    template = pe.amount_truth_template(pe.CaseSet(held, "held_out", "t", "sha"))
    assert list(template["cases"]) == ["h-1"]
    assert template["cases"]["h-1"] == {
        "amount_case": "not_stated",
        "doc_id": DOC,
        "found": [],
        "missing": [],
        "labels": {},
    }
    assert "QUESTION" not in json.dumps(template)


def test_held_out_run_uses_frozen_values_only(tmp_path, catalog, monkeypatch) -> None:
    truth = tmp_path / "truth.json"
    truth.write_text('{"cases": {}}', encoding="utf-8")
    monkeypatch.setattr(pe, "HELD_OUT_TRUTH_PATH", truth)
    ctx = _context(_cache(tmp_path, catalog), catalog)
    held = tuple(replace_split(c) for c in CASES)
    config, raw = pe.require_held_out("sha", _frozen(tmp_path, "sha"), FakeGit(), corpus="corpus")
    report = pe.held_out(ctx, pe.CaseSet(held, "held_out", "test", "sha"), config, raw, None)
    labels = {name: d["config"] for name, d in report["results"].items()}
    assert labels == {
        "hybrid": "hybrid K=5 bm25>=3.6 dense>=0.29",
        "bm25": "bm25 K=5 bm25>=0.6 dense>=-",
        "dense": "dense K=5 bm25>=- dense>=-1",
        "keyword_fallback": "hybrid K=5 bm25>=3.6 dense>=0.29 keyword>=0.6",
    }
    assert report["criterion_10"]["cases"] == ["t-1"]
    assert report["criterion_10"]["status"] in {"pass", "fail"}
    with pytest.raises(pe.EvalError, match="held-out subset"):
        pe.held_out(ctx, pe.CaseSet(CASES, "tuning", "test", "sha"), config, raw, None)


def replace_split(case: dict) -> dict:
    return {**case, "split": "held_out"}


# Preflight ----------------------------------------------------------------------


def test_cache_key_mismatch_fails(tmp_path) -> None:
    path = tmp_path / "other.sqlite3"
    VectorCache(path, pe.CACHE_KEY.__class__("other-model", 512, True, "v0"))
    with pytest.raises(CacheKeyMismatchError):
        pe.open_cache(path)
    with pytest.raises(pe.EvalError, match="no vector cache"):
        pe.open_cache(tmp_path / "absent.sqlite3")


def test_missing_question_vector_fails(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog, questions=False), catalog)
    with pytest.raises(pe.EvalError, match="question vector missing"):
        pe.preflight(ctx, CASES)


def test_missing_passage_vectors_fail(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog, passages=False), catalog)
    with pytest.raises(pe.EvalError, match="passage vectors missing"):
        pe.preflight(ctx, CASES)


def test_wrong_resolver_outcome_fails(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    wrong = _case("t-9", "collision", answerable=True, expected_doc_id="JVM-DOC-PA-21040-2026")
    with pytest.raises(pe.EvalError, match="resolver gave resolved"):
        pe.preflight(ctx, [wrong])


def test_kept_local_question_is_listed_not_failed(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    local = _case("t-3", "collision " * (MAX_RAW_QUESTION_CHARS // 10 + 1), answerable=False)
    assert set(pe.preflight(ctx, [*CASES, local])) == {"t-3"}


def test_grid_rejects_unexpected_dense_fallback(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog, questions=False), catalog)
    with pytest.raises(pe.EvalError, match="unexpected fallback"):
        pe.threshold_grid(ctx, CASES, kept_local={})


# Grid and selection -------------------------------------------------------------


def test_quantile_grid_dedupes_and_adds_minimal() -> None:
    assert pe.quantile_values([1.0] * 10, 1, 0.0) == (0.0, 1.0)
    values = pe.quantile_values([float(i) for i in range(11)], 1, 0.0)
    assert values == (0.0, 1.0, 2.0, 5.0, 8.0, 9.0)


def _summary(**overrides) -> dict:
    base = {
        "cases": 10,
        "resolver_ok": 10,
        "cross_policy_ranked": 0,
        "cross_policy_panel": 0,
        "wrong_version_ranked": 0,
        "wrong_version_panel": 0,
        "forbidden_ranked": 0,
        "forbidden_panel": 0,
        "critical_missed": 0,
        "no_match_accuracy": 1.0,
        "false_results": 0,
        "recall": 0.9,
        "precision": 0.5,
        "mean_chars": 1000.0,
        "mean_passages": 3.0,
    }
    return {**base, **overrides}


def test_selection_rule_order() -> None:
    a = pe.Config("hybrid", 5, 1.0, 0.3)
    b = pe.Config("hybrid", 3, 1.0, 0.3)
    c = pe.Config("hybrid", 3, 2.0, 0.3)
    # Within the recall band (1/N = 0.1), higher precision wins over slightly more recall.
    results = [
        (a, _summary(recall=0.95, precision=0.4)),
        (b, _summary(recall=0.9, precision=0.6)),
        (c, _summary(forbidden_panel=1, precision=0.9)),
    ]
    assert pe.select(results, answerable=10)[0] == b
    # Outside the band, recall wins.
    results[1] = (b, _summary(recall=0.8, precision=0.6))
    assert pe.select(results, answerable=10)[0] == a
    # Critical misses come before everything after the hard constraints.
    results[0] = (a, _summary(recall=0.95, critical_missed=1))
    assert pe.select(results, answerable=10)[0] == b
    # Nothing feasible: NO-GO.
    assert pe.select([(c, _summary(cross_policy_ranked=1))], answerable=10) is None


@pytest.mark.parametrize(
    "violation",
    [
        {"resolver_ok": 9},
        {"cross_policy_ranked": 1},
        {"cross_policy_panel": 1},
        {"wrong_version_ranked": 1},
        {"wrong_version_panel": 1},
        {"forbidden_ranked": 1},
        {"forbidden_panel": 1},
    ],
)
def test_every_hard_constraint_blocks_selection(violation) -> None:
    assert pe.select([(pe.Config("hybrid", 3, 1.0, 0.3), _summary(**violation))], 10) is None


def test_selection_tie_breaks_on_k_then_thresholds() -> None:
    items = [
        (pe.Config("hybrid", 5, 2.0, 0.5), _summary()),
        (pe.Config("hybrid", 3, 1.0, 0.5), _summary()),
        (pe.Config("hybrid", 3, 2.0, 0.4), _summary()),
        (pe.Config("hybrid", 3, 2.0, 0.5), _summary()),
    ]
    assert pe.select(items, answerable=10)[0] == pe.Config("hybrid", 3, 2.0, 0.5)


# Metrics ------------------------------------------------------------------------


def test_metrics_and_empty_precision(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    kept = pe.preflight(ctx, CASES)
    strict = pe.Config("hybrid", 3, 1e6, 1.5)  # nothing can pass
    rows = [pe.evaluate_case(ctx, c, strict, kept) for c in CASES]
    summary = pe.aggregate(rows)
    assert rows[0]["empty"] and rows[0]["precision"] == 0.0 and rows[0]["recall"] == 0.0
    assert summary["wrong_refusals"] == 1 and summary["false_results"] == 0
    assert summary["correct_rejections"] == 1
    assert summary["precision"] == 0.0 and summary["no_match_accuracy"] == 0.5
    # Empty panels give 0 links, not a passed citation check.
    assert summary["citations_total"] == 0 and summary["citation_cases_empty"] == 2


def test_vocabulary_cohort_uses_the_flag_not_the_category(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    kept = pe.preflight(ctx, CASES)
    rows = [pe.evaluate_case(ctx, c, pe.Config("hybrid", 5, 0.0, -1.0), kept) for c in CASES]
    assert rows[0]["category"] == "exact_term" and rows[0]["vocabulary_gap"]
    summary = pe.aggregate(rows)
    assert summary["vocab_cases"] == 1  # t-1 only: t-2 is flagged false and unanswerable


def test_citations_are_counted_per_link(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    kept = pe.preflight(ctx, CASES)
    rows = [pe.evaluate_case(ctx, c, pe.Config("hybrid", 5, 0.0, -1.0), kept) for c in CASES]
    for row in rows:
        assert row["citations_total"] == row["passages_shown"] == len(row["citation_urls"])
        assert row["citations_valid"] == row["citations_total"]
    summary = pe.aggregate(rows)
    assert summary["citations_total"] == sum(r["passages_shown"] for r in rows)


def test_per_category_aggregation(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    kept = pe.preflight(ctx, CASES)
    other = {**CASES[1], "category": "not_in_policy"}
    rows = [
        pe.evaluate_case(ctx, c, pe.Config("hybrid", 3, 3.6, 0.29), kept) for c in (CASES[0], other)
    ]
    groups = pe.by_category(rows)
    assert set(groups) == {"exact_term", "not_in_policy"}
    assert groups["not_in_policy"]["unanswerable"] == 1 and groups["exact_term"]["answerable"] == 1


# Amounts: type-aware, against the hand-written truth ---------------------------


def _amount_panel(catalog, *, label="From the policy document", missing=(), source=None):
    doc = catalog.documents[DOC]
    passage = next(p for p in doc.passages if p.passage_id == DEDUCTIBLE_ROW)
    if source is not None:
        passage = replace(passage, source_text=source)
    item = PanelPassage(
        passage,
        "ranked",
        "",
        label,
        False,
        f"/claims/{CLAIM}/policy-documents/{DOC}/passages/{DEDUCTIBLE_ROW}#p-{DEDUCTIBLE_ROW}",
    )
    statements = tuple(
        MissingAmount(f"The {amount} is not stated in policy document {DOC}", "")
        for amount in missing
    )
    return doc, PolicyPanel("results", doc_id=DOC, passages=(item,), missing=statements)


@pytest.fixture
def amount_ctx(tmp_path, catalog) -> pe.Context:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    labels = {DEDUCTIBLE_ROW: "document"}
    ctx.amount_truth = {
        "a-stated": {"doc_id": DOC, "found": [DEDUCTIBLE_ROW], "missing": [], "labels": labels},
        "a-separate": {
            "doc_id": DOC,
            "found": [DEDUCTIBLE_ROW],
            "missing": ["windstorm or hail deductible"],
            "labels": labels,
        },
        "a-unmigrated": {
            "doc_id": DOC,
            "found": [DEDUCTIBLE_ROW],
            "missing": [],
            "labels": {DEDUCTIBLE_ROW: "not_migrated"},
        },
    }
    return ctx


def _amount_case(case_id: str) -> dict:
    return _case(case_id, "q", answerable=True, amount_case="stated_in_declarations")


def test_amount_correct_when_shown_labelled_cited_and_no_false_missing(amount_ctx, catalog):
    doc, panel = _amount_panel(catalog)
    result = pe.amount_checks(amount_ctx, _amount_case("a-stated"), doc, panel, CLAIM)
    assert result["amount_ok"] and result["amount_values"]


def test_a_true_separate_missing_statement_is_correct(amount_ctx, catalog) -> None:
    # The pc-011 pattern: the general amount is stated, a separate one is not.
    doc, panel = _amount_panel(catalog, missing=["windstorm or hail deductible"])
    result = pe.amount_checks(amount_ctx, _amount_case("a-separate"), doc, panel, CLAIM)
    assert result["amount_ok"]
    doc, panel = _amount_panel(catalog)  # the expected statement is absent
    result = pe.amount_checks(amount_ctx, _amount_case("a-separate"), doc, panel, CLAIM)
    assert not result["amount_missing_ok"]
    assert result["amount_absent_missing"] == ["windstorm or hail deductible"]


@pytest.mark.parametrize(
    ("panel_args", "failed"),
    [
        ({"missing": ["collision deductible"]}, "amount_missing_ok"),
        ({"label": ""}, "amount_labels"),
        ({"label": "From the claim record"}, "amount_labels"),  # non-empty but wrong
        ({"source": "Collision deductible: $9,999"}, "amount_values"),
    ],
)
def test_each_amount_part_fails_on_its_own(amount_ctx, catalog, panel_args, failed) -> None:
    doc, panel = _amount_panel(catalog, **panel_args)
    result = pe.amount_checks(amount_ctx, _amount_case("a-stated"), doc, panel, CLAIM)
    assert not result["amount_ok"] and not result[failed]
    parts = {"amount_present", "amount_values", "amount_labels", "amount_citations"}
    parts.add("amount_missing_ok")
    assert all(result[p] for p in parts - {failed})


def test_amount_label_must_be_the_expected_one(amount_ctx, catalog) -> None:
    doc, panel = _amount_panel(catalog)  # "From the policy document"
    result = pe.amount_checks(amount_ctx, _amount_case("a-unmigrated"), doc, panel, CLAIM)
    assert not result["amount_labels"]
    doc, panel = _amount_panel(catalog, label=pe.AMOUNT_LABELS["not_migrated"])
    result = pe.amount_checks(amount_ctx, _amount_case("a-unmigrated"), doc, panel, CLAIM)
    assert result["amount_labels"] and result["amount_ok"]


def test_amount_citation_is_not_applicable_without_a_claim(amount_ctx, catalog) -> None:
    doc, panel = _amount_panel(catalog)
    result = pe.amount_checks(amount_ctx, _amount_case("a-stated"), doc, panel, "")
    assert result["amount_citations"] is None and result["amount_ok"]


def test_amount_case_without_truth_stops_the_run(amount_ctx, catalog) -> None:
    doc, panel = _amount_panel(catalog)
    with pytest.raises(pe.EvalError, match="without amount truth"):
        pe.amount_checks(amount_ctx, _amount_case("unknown"), doc, panel, CLAIM)


# Citations opened in the app ----------------------------------------------------


def test_functional_citation_check_opens_the_cited_passage() -> None:
    good = f"/claims/{CLAIM}/policy-documents/{DOC}/passages/{DEDUCTIBLE_ROW}"
    bad = f"/claims/{CLAIM}/policy-documents/{DOC}/passages/no-such-passage"
    other = f"/claims/{CLAIM}/policy-documents/JVM-DOC-PA-21040-2026/passages/coverages-4"
    assert pe.verify_citations([good, bad, other], Settings()) == {
        good: True,
        bad: False,
        other: False,
    }


# Runs ---------------------------------------------------------------------------


def test_end_to_end_tuning_is_offline(tmp_path, catalog) -> None:
    ctx = _context(_cache(tmp_path, catalog), catalog)
    assert ctx.searcher.embedder is None
    case_set = pe.CaseSet(CASES, "tuning", "test", "sha")
    report = pe.tune(ctx, case_set)
    assert set(report["configs_evaluated"]) == {"hybrid", "bm25", "dense"}
    assert report["grid"]["bm25"][0] == 0.0 and report["grid"]["dense"][0] == -1.0
    assert report["release_status"].startswith("not evaluated")
    for row in report["all"]["hybrid"]:
        assert row["summary"]["cross_policy_panel"] == 0
    with pytest.raises(pe.EvalError, match="tuning subset only"):
        pe.tune(ctx, pe.CaseSet(CASES, "held_out", "test", "sha"))


def test_no_go_exits_non_zero(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(pe, "open_cache", lambda path: None)
    monkeypatch.setattr(pe, "build_context", lambda settings, cache: None)
    monkeypatch.setattr(pe, "OUT_DIR", tmp_path)
    report = {"run_at": "2026-12-17T00:00:00+00:00", "tuning_config_found": False}
    monkeypatch.setattr(
        pe, "tune", lambda ctx, case_set, settings: {**report, "release_status": "x"}
    )
    assert pe.main([]) == pe.EXIT_NO_GO
