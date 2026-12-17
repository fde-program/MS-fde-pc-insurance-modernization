"""Regression tests for the second T2/T3 review (P01-P10; B01-B05 are in
test_policy_missing_amounts.py). Fake embeddings and stub clients only.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.modernization.contracts import EmbeddingResult
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_logging import (
    POLICY_LOGGER,
    PolicyPathFilter,
    configure_policy_logging,
    redact_policy_path,
)
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_results import refresh_question_boundary
from app.modernization.policy_retrieval import (
    KEYWORD_ONLY_NOTICE,
    NO_EMBEDDER,
    PolicySearcher,
)
from app.modernization.vector_cache import CORPUS, VectorCache
from scripts.policy_ingest import live_run
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder, fake_vector, unit_vector
from tests.policy_panel_support import (
    ADJUSTER,
    CONFIG,
    DOCS,
    ask,
    fake_cache,
    install_searcher,
    make_settings,
    panel_html,
    titan_embedder,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_", "LOSS_DESK_POLICY"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(DOCS)


@pytest.fixture
def app(tmp_path):
    application = create_app(make_settings(tmp_path))
    application.state.policy_cooldown_seconds = 0
    return application


@pytest.fixture
def adjuster(app):
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        yield client


# P01: reference fragments and joined names never leave our servers --------------------


@pytest.mark.parametrize(
    ("question", "forbidden"),
    [
        ("JVM-CL250902 hail", ["250902", "cl250902"]),
        ("AS400-884219_a hail", ["884219"]),
        ("june-okafor hail", ["june", "okafor"]),
        ("June_Okafor hail", ["june", "okafor"]),
        ("okafor.june hail", ["okafor", "june"]),
        ("riley-north roof", ["riley", "north"]),
        ("claim 250902 roof", ["250902"]),
    ],
)
def test_reference_fragments_and_joined_names_are_not_sent(
    adjuster, app, tmp_path, question, forbidden
):
    embedder, factory = titan_embedder(app)
    install_searcher(app, embedder=embedder, cache=fake_cache(tmp_path / "v.sqlite3", app))
    ask(adjuster, "JVM-CL-250902", question)
    for call in factory.invocations:
        text = json.loads(call["body"])["inputText"].lower()
        for value in forbidden:
            assert value not in text, (question, text)


def test_dollar_amounts_in_questions_still_go_out(catalog):
    boundary = default_boundary(catalog)
    assert boundary.question_input("Is there a $100000 limit on hail?").text is not None


# P02 and P03: access logs and the policy record ---------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/claims/JVM-CL-250902/policy-wording", "/claims/{claim}/policy-wording"),
        (
            "/claims/JVM-CL-250902/policy-documents/JVM-DOC-HO-19307-2025/passages/coverages-1",
            "/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}",
        ),
        ("/claims/JVM-CL-250902", "/claims/JVM-CL-250902"),  # Week 1 route: unchanged
        ("/claims/JVM-CL-250902/brief", "/claims/JVM-CL-250902/brief"),
    ],
)
def test_access_log_paths_of_policy_routes_are_templated(path, expected):
    assert redact_policy_path(path) == expected


def test_uvicorn_access_record_holds_no_claim_or_document_id(app):
    # The record exactly as uvicorn's HTTP protocol logs it.
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        (
            "127.0.0.1:5000",
            "GET",
            "/claims/JVM-CL-250902/policy-documents/JVM-DOC-HO-19307-2025/passages/x-1",
            "1.1",
            200,
        ),
        None,
    )
    access = logging.getLogger("uvicorn.access")
    assert any(isinstance(f, PolicyPathFilter) for f in access.filters)
    assert access.filter(record)
    message = record.getMessage()
    assert "250902" not in message and "19307" not in message
    assert message.endswith(
        '"GET /claims/{claim}/policy-documents/{doc_id}/passages/{passage_id} HTTP/1.1" 200'
    )


def test_policy_record_is_written_at_info_once_by_default(monkeypatch, capsys):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    configure_policy_logging()
    configure_policy_logging()  # idempotent
    logger = logging.getLogger(POLICY_LOGGER)
    assert logger.getEffectiveLevel() == logging.INFO
    logger.info("policy_question claim=claim-x")
    assert capsys.readouterr().err.count("policy_question claim=claim-x") == 1


# P04 and P05: keyword fallback without vectors or with an unreadable cache -------------


def test_no_query_embedding_without_document_vectors(catalog):
    embedder = FakeEmbedder()
    searcher = PolicySearcher(default_boundary(catalog), CONFIG, cache=None, embedder=embedder)
    resolution = catalog.resolve("JVM-HO-19307", date(2026, 10, 28))
    result = searcher.search(resolution, "hail damage to the roof", log=False)
    assert embedder.calls == []
    assert result.keyword_only and result.fallback_reason == NO_EMBEDDER
    assert result.notice == KEYWORD_ONLY_NOTICE


def test_an_unreadable_cache_falls_back_to_keywords(adjuster, app, tmp_path, monkeypatch):
    cache = fake_cache(tmp_path / "v.sqlite3", app)
    embedder = FakeEmbedder()
    install_searcher(app, embedder=embedder, cache=cache)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(VectorCache, "get_many", broken)
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    assert response.status_code == 200
    assert KEYWORD_ONLY_NOTICE in panel_html(response)
    assert embedder.calls == []


def test_a_stored_value_of_the_wrong_type_is_a_missing_vector(tmp_path):
    from app.modernization.policy_retrieval import CACHE_KEY

    cache = VectorCache(tmp_path / "v.sqlite3", CACHE_KEY)
    assert cache._decode(None) is None  # type: ignore[arg-type]


# P06: names from the live policy mirror are removed from questions ---------------------


def test_a_holder_added_to_the_mirror_is_scrubbed(adjuster, app, tmp_path):
    embedder, factory = titan_embedder(app)
    install_searcher(app, embedder=embedder, cache=fake_cache(tmp_path / "v.sqlite3", app))
    with sqlite3.connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE policies SET holder_name = ?, property_address = ? WHERE policy_number = ?",
            ("Quillon Brask", "61 Larkspur Terrace, Cedar Reach, WA", "JVM-HO-19307"),
        )
    ask(adjuster, "JVM-CL-260016", "Quillon Brask at 61 Larkspur Terrace says hail hit the roof")
    payloads = [json.loads(c["body"])["inputText"].lower() for c in factory.invocations]
    assert payloads
    for text in payloads:
        assert "quillon" not in text and "brask" not in text and "larkspur" not in text


def test_the_mirror_never_changes_passage_inputs(catalog):
    searcher = PolicySearcher(default_boundary(catalog), CONFIG)
    refresh_question_boundary(searcher, catalog, [("Quillon Brask", "61 Larkspur Terrace")])
    assert searcher.question_boundary is not None
    document = catalog.documents["JVM-DOC-HO-19307-2025"]
    for passage in document.passages:
        assert searcher.boundary.passage_input(passage) == default_boundary(catalog).passage_input(
            passage
        )


# P07: the document view labels amounts line by line ------------------------------------


def test_document_view_labels_only_the_not_migrated_lines(adjuster):
    base = "/claims/JVM-CL-250902/policy-documents/JVM-DOC-HO-19307-2025/passages/"
    page = adjuster.get(base + "coverages-1").text
    labels = {}
    for passage_id in ("coverages-1", "coverages-2", "deductibles-1"):
        block = page.split(f'id="p-{passage_id}"', 1)[1].split("</div>", 1)[0]
        labels[passage_id] = "Not migrated)" in block
    assert labels == {"coverages-1": True, "coverages-2": False, "deductibles-1": True}


# P08 and P09: pruning waits for both phases; a phase that did not run is not complete ---


class _FailQuestions:
    """Embeds corpus texts; every evaluation question stays throttled."""

    model_id = "amazon.titan-embed-text-v2:0"
    dimensions = 512
    normalize = True

    def __init__(self, questions: set[str]) -> None:
        self.questions = questions

    def embed(self, text: str) -> EmbeddingResult:
        if text in self.questions:
            return EmbeddingResult("fake", self.model_id, (), 0, True, "throttled")
        return EmbeddingResult("fake", self.model_id, fake_vector(text), 3, False)


def test_a_failed_question_phase_prunes_no_corpus_vector(tmp_path, monkeypatch):
    from app.modernization.policy_retrieval import CACHE_KEY

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "JVM-DOC-HO-19307-2025.md").write_text(
        next(DOCS.rglob("JVM-DOC-HO-19307-2025.md")).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cases = tmp_path / "cases.json"
    cases.write_text(
        json.dumps({"cases": [{"id": "q1", "question": "hail dinged the roof"}]}),
        encoding="utf-8",
    )
    cache_path = tmp_path / "c.sqlite3"
    stale = VectorCache(cache_path, CACHE_KEY)
    stale.put("a" * 64, unit_vector("a"), 1, CORPUS)
    settings = Settings(policy_documents_dir=folder, policy_vector_cache_path=cache_path)
    out = tmp_path / "out"
    code = live_run(
        settings,
        out,
        cases,
        reset=False,
        usd_per_1k=None,
        as_of=date(2026, 12, 14),
        embedder=_FailQuestions({"hail dinged the roof"}),
        sleep=lambda seconds: None,
    )
    assert code == 1
    assert VectorCache(cache_path, CACHE_KEY).get("a" * 64) is not None
    record = json.loads(next(out.glob("live-record-*.json")).read_text(encoding="utf-8"))
    assert record["vectors_removed"] == 0
    assert record["corpus"]["complete"] is True
    assert record["questions"]["complete"] is False


def test_a_phase_that_did_not_run_is_not_complete():
    from scripts.policy_ingest import EmbedStats, _stats

    data = _stats(EmbedStats(), ran=False)
    assert data["status"] == "not_run" and data["complete"] is False


# P10: an empty cache-path variable means the default path ------------------------------


def test_an_empty_cache_path_variable_uses_the_default(monkeypatch):
    monkeypatch.setenv("LOSS_DESK_POLICY_VECTOR_CACHE", "  ")
    assert Settings.from_env().policy_vector_cache_path == Settings().policy_vector_cache_path
