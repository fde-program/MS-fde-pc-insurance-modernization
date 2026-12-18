"""T2 AC8/AC9 (T4 review M2): keyword-only mode uses its own BM25 threshold.

When hybrid search has no usable query vector it degrades to keywords. The hybrid BM25
threshold was tuned alongside dense similarity; keyword-only mode uses the standalone
BM25 threshold when the configuration sets one. No network, fake embeddings only.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from app.config import FIXTURES_DIR, Settings
from app.modernization.policy_documents import PolicyCatalog, Resolved
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_retrieval import CACHE_KEY, PolicySearcher, RetrievalConfig
from app.modernization.vector_cache import CORPUS, VectorCache, text_hash
from scripts.policy_ingest import embed_missing
from tests.policy_fakes import FakeEmbedder

QUESTION = "Is there a deductible for wind or hail damage to the roof?"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("AWS_BEARER_TOKEN_BEDROCK", "FDE_GATEWAY_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(Settings().policy_documents_dir)


@pytest.fixture(scope="module")
def boundary(catalog):
    return default_boundary(catalog, FIXTURES_DIR / "polaris")


@pytest.fixture(scope="module")
def resolved(catalog) -> Resolved:
    resolution = catalog.resolve("JVM-HO-19307", date(2026, 3, 1))
    assert isinstance(resolution, Resolved)
    return resolution


def _config(bm25: float, keyword: float | None = None) -> RetrievalConfig:
    return RetrievalConfig("draft", 5, bm25, 0.3, keyword_bm25_threshold=keyword)


def _passed(result) -> set[str]:
    return {s.passage.passage_id for s in result.ranking if s.passed}


def _bm25_at_least(result, threshold: float) -> set[str]:
    return {s.passage.passage_id for s in result.ranking if s.bm25 > 0 and s.bm25 >= threshold}


def test_keyword_only_mode_uses_the_keyword_threshold(boundary, resolved) -> None:
    strict = PolicySearcher(boundary, _config(1e6, keyword=0.6))  # no cache: keyword-only
    result = strict.search(resolved, QUESTION, log=False)
    assert result.keyword_only and result.state == "results"
    assert _passed(result) == _bm25_at_least(result, 0.6)


def test_without_a_keyword_threshold_the_hybrid_bm25_threshold_applies(boundary, resolved):
    result = PolicySearcher(boundary, _config(3.6)).search(resolved, QUESTION, log=False)
    assert result.keyword_only
    assert _passed(result) == _bm25_at_least(result, 3.6)


def test_the_keyword_threshold_does_not_touch_hybrid_ranking(tmp_path, boundary, resolved):
    cache = VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)
    texts = {}
    for passage in resolved.document.passages:
        out = boundary.passage_input(passage)
        if out.text:
            texts[text_hash(out.text)] = out.text
    embed_missing(texts, cache, FakeEmbedder(), CORPUS)
    embedder = FakeEmbedder()
    plain = PolicySearcher(boundary, _config(3.6), cache=cache, embedder=embedder)
    with_keyword = PolicySearcher(boundary, _config(3.6, 0.6), cache=cache, embedder=embedder)
    a = plain.search(resolved, QUESTION, log=False)
    b = with_keyword.search(resolved, QUESTION, log=False)
    assert not a.keyword_only and not b.keyword_only
    assert [s.passage.passage_id for s in a.passages] == [s.passage.passage_id for s in b.passages]


def test_the_keyword_threshold_is_read_from_the_configuration(tmp_path) -> None:
    path = tmp_path / "config.json"
    base = {"status": "draft", "k": 5, "bm25_threshold": 3.6, "dense_threshold": 0.29}
    path.write_text(json.dumps(base), encoding="utf-8")
    assert RetrievalConfig.load(path).keyword_threshold == 3.6
    path.write_text(json.dumps({**base, "keyword_bm25_threshold": 0.6}), encoding="utf-8")
    assert RetrievalConfig.load(path).keyword_threshold == 0.6
