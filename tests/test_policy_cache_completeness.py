"""Trainer review (PR #23): a partly filled vector cache never runs as silent hybrid.

When any embedding-eligible passage of the resolved document has no cached vector, the
search falls back to keyword search with the keyword-only notice (reason
``cache_incomplete``) instead of leaving those passages out of semantic ranking. An
incomplete set is not remembered, so hybrid search returns once the cache is filled.
Fake embeddings only; no live call.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import FIXTURES_DIR, Settings
from app.main import create_app
from app.modernization.embeddings import PRIVACY_BLOCKED, CacheKey
from app.modernization.policy_documents import Passage, PolicyCatalog, Resolved
from app.modernization.policy_privacy import (
    PrivacyBoundary,
    build_identities,
    fixture_mirror_identities,
)
from app.modernization.policy_retrieval import (
    CACHE_INCOMPLETE,
    CACHE_KEY,
    KEYWORD_ONLY_NOTICE,
    MODEL_MISMATCH,
    NO_EMBEDDER,
    PRIVACY_NOTICE,
    PolicySearcher,
    RetrievalConfig,
)
from app.modernization.vector_cache import (
    CORPUS,
    CacheKeyMismatchError,
    VectorCache,
    text_hash,
)
from scripts.policy_ingest import embed_missing
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder
from tests.policy_panel_support import ADJUSTER, ask, install_searcher, make_settings, panel_html

DOCS = Settings().policy_documents_dir
# Hybrid BM25 3.6 with the keyword-only threshold 0.6, as frozen (values only, no file).
CONFIG = RetrievalConfig("draft", 5, 3.6, 0.3, keyword_bm25_threshold=0.6)
QUESTION = "water damage to the roof and the deductible"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(DOCS)


@pytest.fixture(scope="module")
def boundary(catalog) -> PrivacyBoundary:
    return PrivacyBoundary(
        build_identities(catalog, fixture_mirror_identities(FIXTURES_DIR / "polaris"))
    )


def _resolved(catalog, policy="JVM-HO-19307", day=date(2026, 3, 1)) -> Resolved:
    resolution = catalog.resolve(policy, day)
    assert isinstance(resolution, Resolved)
    return resolution


def _eligible(boundary, passages) -> dict[str, str]:
    """passage_id -> outbound text, for embedding-eligible passages only."""
    found = {}
    for passage in passages:
        outbound = boundary.passage_input(passage)
        if outbound.text is not None:
            found[passage.passage_id] = outbound.text
    return found


def _searchable(boundary, resolution) -> tuple[Passage, ...]:
    return tuple(p for p in resolution.document.passages if not boundary.identity_row(p))


def _fill(path: Path, texts, key: CacheKey = CACHE_KEY) -> None:
    """Write fake vectors with a writable cache, as an ingestion run would."""
    embed_missing({text_hash(t): t for t in texts}, VectorCache(path, key), FakeEmbedder(), CORPUS)


# Same model and size, another privacy rules version: valid vectors, incompatible key.
OTHER_KEY = CacheKey(
    CACHE_KEY.model_id, CACHE_KEY.dimensions, CACHE_KEY.normalize, "chunks-1+privacy-9+input-1"
)


def _partial_cache(path, boundary, resolution, *, missing=1) -> list[str]:
    """Cache every eligible passage of the document but the first ``missing``; return
    the texts left out."""
    texts = list(_eligible(boundary, _searchable(boundary, resolution)).values())
    _fill(path, texts[missing:])
    return texts[:missing]


def _read_only(path: Path) -> VectorCache:
    cache = VectorCache.open_read_only(path, CACHE_KEY)
    assert cache is not None
    return cache


def test_partial_cache_falls_back_to_keywords_with_the_notice(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    _partial_cache(path, boundary, resolution)
    embedder = FakeEmbedder()
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=embedder)
    result = searcher.search(resolution, QUESTION)
    assert result.keyword_only and result.fallback_reason == CACHE_INCOMPLETE
    assert result.notice == KEYWORD_ONLY_NOTICE
    assert all(s.dense is None for s in result.ranking)
    assert embedder.calls == []  # no question vector without usable passage vectors
    # The keyword-only threshold (0.6) applies, not the hybrid BM25 threshold (3.6).
    assert result.passages
    assert {s.passage.passage_id for s in result.ranking if s.passed} == {
        s.passage.passage_id for s in result.ranking if s.bm25 >= 0.6 and s.bm25 > 0
    }
    assert any(s.bm25 < 3.6 for s in result.passages)


def test_hybrid_search_recovers_once_the_missing_vectors_are_cached(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    missing = _partial_cache(path, boundary, resolution, missing=2)
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    assert searcher.search(resolution, QUESTION).fallback_reason == CACHE_INCOMPLETE
    _fill(path, missing)  # e.g. an ingestion run completes while the app is running
    result = searcher.search(resolution, QUESTION)
    assert not result.keyword_only and result.fallback_reason == "" and result.notice == ""
    eligible = _eligible(boundary, _searchable(boundary, resolution))
    assert {s.passage.passage_id for s in result.ranking if s.dense is not None} == set(eligible)


def test_complete_cache_runs_as_hybrid(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    _fill(path, _eligible(boundary, _searchable(boundary, resolution)).values())
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    result = searcher.search(resolution, QUESTION)
    assert not result.keyword_only and result.fallback_reason == "" and result.notice == ""


def test_only_eligible_passages_count_towards_completeness(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    passages = _searchable(boundary, resolution)
    eligible = _eligible(boundary, passages)
    local_only = [p for p in passages if p.passage_id not in eligible]
    assert local_only  # the document has passages that are never embedded
    path = tmp_path / "v.sqlite3"
    _fill(path, eligible.values())
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    result = searcher.search(resolution, QUESTION)
    assert not result.keyword_only
    dense = {s.passage.passage_id for s in result.ranking if s.dense is not None}
    assert dense == set(eligible)
    assert not dense & {p.passage_id for p in local_only}


def test_an_incomplete_document_does_not_affect_a_complete_one(tmp_path, catalog, boundary):
    home = _resolved(catalog)
    auto = _resolved(catalog, "JVM-PA-18732", date(2026, 6, 1))
    path = tmp_path / "v.sqlite3"
    _partial_cache(path, boundary, home)
    _fill(path, _eligible(boundary, _searchable(boundary, auto)).values())
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    assert searcher.search(home, QUESTION).fallback_reason == CACHE_INCOMPLETE
    other = searcher.search(auto, "collision deductible for the bumper")
    assert not other.keyword_only and other.fallback_reason == ""
    assert searcher.search(home, QUESTION).fallback_reason == CACHE_INCOMPLETE


def test_incomplete_cache_log_has_counts_and_no_text(tmp_path, catalog, boundary, caplog):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    left_out = _partial_cache(path, boundary, resolution)
    eligible = len(_eligible(boundary, _searchable(boundary, resolution)))
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    with caplog.at_level(logging.INFO):
        searcher.search(resolution, QUESTION)
    assert f"cache=incomplete cached={eligible - 1} eligible={eligible}" in caplog.text
    assert "reason=cache_incomplete" in caplog.text
    assert QUESTION not in caplog.text and left_out[0][:40] not in caplog.text


def test_a_document_with_no_cached_vectors_is_still_reported_as_unavailable(
    tmp_path, catalog, boundary
):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    other = _resolved(catalog, "JVM-PA-18732", date(2026, 6, 1))
    _fill(path, _eligible(boundary, _searchable(boundary, other)).values())
    embedder = FakeEmbedder()
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=embedder)
    result = searcher.search(resolution, QUESTION)
    assert result.keyword_only and result.fallback_reason == NO_EMBEDDER
    assert result.notice == KEYWORD_ONLY_NOTICE and embedder.calls == []
    # Not remembered either: once the document is ingested, hybrid search returns.
    _fill(path, _eligible(boundary, _searchable(boundary, resolution)).values())
    assert not searcher.search(resolution, QUESTION).keyword_only


def test_existing_fallback_reasons_and_notices_are_unchanged(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    no_cache = PolicySearcher(boundary, CONFIG, embedder=FakeEmbedder())
    result = no_cache.search(resolution, QUESTION)
    assert (result.fallback_reason, result.notice) == (NO_EMBEDDER, KEYWORD_ONLY_NOTICE)

    path = tmp_path / "v.sqlite3"
    _partial_cache(path, boundary, resolution)
    privacy = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=FakeEmbedder())
    result = privacy.search(resolution, "account 123456789 roof")
    assert (result.fallback_reason, result.notice) == (PRIVACY_BLOCKED, PRIVACY_NOTICE)

    class Unreadable(VectorCache):
        def get_many(self, hashes):
            raise sqlite3.OperationalError("disk I/O error")

    unreadable = Unreadable(tmp_path / "u.sqlite3", CACHE_KEY)
    searcher = PolicySearcher(boundary, CONFIG, cache=unreadable, embedder=FakeEmbedder())
    result = searcher.search(resolution, QUESTION)
    assert result.keyword_only and result.notice == KEYWORD_ONLY_NOTICE
    assert result.fallback_reason == NO_EMBEDDER  # unreadable passage vectors, as before


def test_panel_shows_keyword_results_with_the_notice_on_a_partial_cache(tmp_path, catalog):
    app = create_app(make_settings(tmp_path))
    app.state.policy_cooldown_seconds = 0
    app_boundary = install_searcher(app).boundary
    resolution = _resolved(app.state.policy_catalog)  # JVM-CL-260016's document
    path = tmp_path / "v.sqlite3"
    _partial_cache(path, app_boundary, resolution)
    embedder = FakeEmbedder()
    install_searcher(app, embedder=embedder, cache=_read_only(path))
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        response = ask(client, "JVM-CL-260016", "hail damage to the roof shingles")
    panel = panel_html(response)
    assert KEYWORD_ONLY_NOTICE in panel and 'data-passage="' in panel
    assert embedder.calls == []


# Review F02: a cache file replaced by another key's cache is never read -------------


def test_a_replacement_cache_for_another_key_is_refused_without_a_call(tmp_path, catalog, boundary):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    _partial_cache(path, boundary, resolution)
    embedder = FakeEmbedder()
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=embedder)
    assert searcher.search(resolution, QUESTION).fallback_reason == CACHE_INCOMPLETE
    # Ingestion replaces the file with a complete cache built for another index version.
    replacement = tmp_path / "replacement.sqlite3"
    _fill(replacement, _eligible(boundary, _searchable(boundary, resolution)).values(), OTHER_KEY)
    os.replace(replacement, path)
    result = searcher.search(resolution, QUESTION)
    assert result.keyword_only and result.notice == KEYWORD_ONLY_NOTICE
    assert result.fallback_reason == NO_EMBEDDER  # no passage vectors are usable
    assert all(s.dense is None for s in result.ranking)
    assert embedder.calls == []


def test_a_replacement_after_vectors_were_kept_refuses_the_question_vector(
    tmp_path, catalog, boundary
):
    resolution = _resolved(catalog)
    path = tmp_path / "v.sqlite3"
    texts = list(_eligible(boundary, _searchable(boundary, resolution)).values())
    _fill(path, texts)
    embedder = FakeEmbedder()
    searcher = PolicySearcher(boundary, CONFIG, cache=_read_only(path), embedder=embedder)
    assert not searcher.search(resolution, QUESTION).keyword_only  # vectors now kept
    calls = len(embedder.calls)
    replacement = tmp_path / "replacement.sqlite3"
    _fill(replacement, texts, OTHER_KEY)
    os.replace(replacement, path)
    result = searcher.search(resolution, "hail damage to the roof shingles")
    assert result.keyword_only and result.fallback_reason == MODEL_MISMATCH
    assert len(embedder.calls) == calls  # no external call after the replacement


def test_reads_check_the_stored_cache_key_every_time(tmp_path):
    path = tmp_path / "v.sqlite3"
    _fill(path, ["hail on the roof"])
    cache = _read_only(path)
    assert cache.get_many([text_hash("hail on the roof")])
    replacement = tmp_path / "replacement.sqlite3"
    _fill(replacement, ["hail on the roof"], OTHER_KEY)
    os.replace(replacement, path)
    with pytest.raises(CacheKeyMismatchError):
        cache.get_many([text_hash("hail on the roof")])
