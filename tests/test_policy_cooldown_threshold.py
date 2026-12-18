"""Final review M02: the panel's cooldown uses the frozen keyword-only threshold.

During the cooldown the panel searches with the BM25 method and makes no external call.
It must rank exactly like the evaluated keyword fallback (hybrid with no query vector,
keyword-only BM25 threshold), not with the hybrid BM25 threshold. Fake embeddings only;
no network, no credentials.
"""

from __future__ import annotations

import os
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import FIXTURES_DIR, Settings
from app.main import create_app
from app.modernization.policy_documents import PolicyCatalog, Resolved
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_results import COOLDOWN_NOTICE
from app.modernization.policy_retrieval import PolicySearcher, RetrievalConfig
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder
from tests.policy_panel_support import (
    ADJUSTER,
    ask,
    fake_cache,
    install_searcher,
    make_settings,
    panel_html,
)

QUESTION = "Is there a deductible for wind or hail damage to the roof?"
CLAIM = "JVM-CL-260016"  # JVM-DOC-HO-19307-2025
RANKED_RE = re.compile(r'data-passage="([^"]+)" data-role="ranked"')


def _config(bm25: float, keyword: float | None = None, k: int = 5) -> RetrievalConfig:
    return RetrievalConfig("draft", k, bm25, 0.3, keyword_bm25_threshold=keyword)


def _passed(result) -> set[str]:
    return {s.passage.passage_id for s in result.ranking if s.passed}


def _bm25_at_least(result, threshold: float) -> set[str]:
    return {s.passage.passage_id for s in result.ranking if s.bm25 > 0 and s.bm25 >= threshold}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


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


def test_the_question_separates_the_two_thresholds(boundary, resolved):
    """Guards the tests below: some passage scores between 0.6 and 3.6."""
    result = PolicySearcher(boundary, _config(3.6, 0.6)).search(
        resolved, QUESTION, method="bm25", log=False
    )
    assert _bm25_at_least(result, 0.6) - _bm25_at_least(result, 3.6)


def test_the_bm25_method_uses_the_keyword_only_threshold(boundary, resolved):
    result = PolicySearcher(boundary, _config(3.6, 0.6)).search(
        resolved, QUESTION, method="bm25", log=False
    )
    assert _passed(result) == _bm25_at_least(result, 0.6)


def test_the_bm25_method_ranks_like_the_evaluated_keyword_fallback(boundary, resolved):
    searcher = PolicySearcher(boundary, _config(3.6, 0.6))  # no cache: hybrid degrades
    fallback = searcher.search(resolved, QUESTION, method="hybrid", log=False)
    cooldown = searcher.search(resolved, QUESTION, method="bm25", log=False)
    assert fallback.keyword_only
    assert [s.passage.passage_id for s in cooldown.passages] == [
        s.passage.passage_id for s in fallback.passages
    ]


def test_without_a_keyword_threshold_the_bm25_method_is_unchanged(boundary, resolved):
    """The harness's standalone BM25 sets no keyword threshold: its results are unchanged."""
    for threshold in (0.6, 3.6):
        result = PolicySearcher(boundary, _config(threshold)).search(
            resolved, QUESTION, method="bm25", log=False
        )
        assert _passed(result) == _bm25_at_least(result, threshold)


def test_the_frozen_configuration_is_unchanged():
    config = RetrievalConfig.load()
    assert config.status == "frozen"
    assert (config.k, config.bm25_threshold, config.dense_threshold) == (5, 3.6, 0.29)
    assert (config.rrf_k, config.keyword_threshold) == (60, 0.6)


def test_the_panel_cooldown_shows_the_keyword_fallback_results(tmp_path, boundary, resolved):
    app = create_app(make_settings(tmp_path))
    app.state.policy_cooldown_seconds = 60
    embedder = FakeEmbedder()
    config = _config(3.6, 0.6)
    install_searcher(
        app, embedder=embedder, cache=fake_cache(tmp_path / "v.sqlite3", app), config=config
    )
    expected = PolicySearcher(boundary, config).search(resolved, QUESTION, log=False)
    assert expected.keyword_only and expected.passages
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        ask(client, CLAIM, "hail damage to the roof shingles")
        second = ask(client, CLAIM, QUESTION)
    assert len(embedder.calls) == 1, "no external call during the cooldown"
    panel = panel_html(second)
    assert COOLDOWN_NOTICE in panel
    assert RANKED_RE.findall(panel) == [s.passage.passage_id for s in expected.passages]
