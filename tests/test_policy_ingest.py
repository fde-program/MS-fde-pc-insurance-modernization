"""T2 AC6, AC7: the versioned vector cache and repeatable, resumable ingestion.

A fake embedder counts calls; no network and no credentials.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from array import array
from datetime import date
from pathlib import Path

import pytest

from app.config import Settings
from app.modernization.embeddings import CacheKey
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_retrieval import CACHE_KEY, INDEX_VERSION
from app.modernization.vector_cache import (
    CORPUS,
    EVAL,
    CacheKeyMismatchError,
    VectorCache,
    text_hash,
)
from scripts import policy_ingest
from scripts.policy_ingest import (
    build_boundary,
    embed_missing,
    live_run,
    plan_corpus,
    plan_questions,
)
from tests.policy_fakes import FakeEmbedder, unit_vector

SOURCE = Settings().policy_documents_dir
BASE_DOC = "JVM-DOC-HO-19307-2025"
SECOND_DOC = "JVM-DOC-HO-17254-2024"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


def _source(doc_id: str) -> Path:
    return next(SOURCE.rglob(f"{doc_id}.md"))


@pytest.fixture
def folder(tmp_path) -> Path:
    target = tmp_path / "docs"
    target.mkdir()
    shutil.copy(_source(BASE_DOC), target)
    return target


def _run(folder: Path, cache: VectorCache, embedder: FakeEmbedder, **kwargs):
    catalog = PolicyCatalog.load(folder)
    plan = plan_corpus(catalog, build_boundary(catalog))
    stats = embed_missing(plan.texts, cache, embedder, CORPUS, **kwargs)
    if stats.complete:
        cache.retain(plan.texts, CORPUS)
    return plan, stats


@pytest.fixture
def cache(tmp_path) -> VectorCache:
    return VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)


# AC6: cache key, deduplication, validation ---------------------------------------


@pytest.mark.parametrize(
    "other",
    [
        CacheKey("amazon.titan-embed-text-v1", 512, True, INDEX_VERSION),
        CacheKey(CACHE_KEY.model_id, 1024, True, INDEX_VERSION),
        CacheKey(CACHE_KEY.model_id, 512, False, INDEX_VERSION),
        CacheKey(CACHE_KEY.model_id, 512, True, "chunks-2+privacy-1+input-1"),
    ],
)
def test_any_cache_key_difference_rejects_the_whole_cache(cache, other):
    cache.put("a" * 64, unit_vector("a"), 1, CORPUS)
    with pytest.raises(CacheKeyMismatchError):
        VectorCache(cache.path, other)
    assert VectorCache(cache.path, CACHE_KEY).get("a" * 64) is not None


def test_index_version_names_chunking_privacy_and_input_rules():
    assert INDEX_VERSION.count("+") == 2
    assert CACHE_KEY.as_dict() == {
        "model_id": "amazon.titan-embed-text-v2:0",
        "dimensions": "512",
        "normalize": "true",
        "index_version": INDEX_VERSION,
    }


def test_reset_starts_an_empty_cache_for_the_new_key(cache):
    cache.put("a" * 64, unit_vector("a"), 1, CORPUS)
    other = CacheKey(CACHE_KEY.model_id, 512, True, "chunks-9+privacy-1+input-1")
    fresh = VectorCache.reset(cache.path, other)
    assert fresh.counts()["vectors"] == 0


def test_cache_stores_no_text_or_document_ids(folder, cache):
    _run(folder, cache, FakeEmbedder())
    with sqlite3.connect(cache.path) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        dump = "\n".join(connection.iterdump())
    assert {t[0] for t in tables} == {"meta", "vectors", "refs"}
    assert "JVM" not in dump and "Coverage" not in dump


def test_invalid_stored_vectors_are_treated_as_missing(cache):
    with sqlite3.connect(cache.path) as connection:
        connection.execute(
            "INSERT INTO vectors (text_hash, vector) VALUES (?, ?)",
            ("b" * 64, array("f", [3.0] + [0.0] * 511).tobytes()),
        )
        connection.execute(
            "INSERT INTO vectors (text_hash, vector) VALUES (?, ?)", ("c" * 64, b"\x00\x01")
        )
    assert cache.get_many(["b" * 64, "c" * 64]) == {}


def test_put_refuses_an_invalid_vector(cache):
    with pytest.raises(ValueError):
        cache.put("d" * 64, (0.5,) * 512, 1, CORPUS)


def test_identical_texts_in_two_documents_share_one_vector(folder, cache, tmp_path):
    shutil.copy(_source(SECOND_DOC), folder)
    embedder = FakeEmbedder()
    plan, stats = _run(folder, cache, embedder)
    assert plan.eligible > plan.unique_inputs  # shared clauses exist across the two
    assert len(embedder.calls) == plan.unique_inputs == stats.embedded
    assert len(set(embedder.calls)) == len(embedder.calls)
    # Each document keeps its own passages and ids; only the vector is shared.
    catalog = PolicyCatalog.load(folder)
    assert {p.doc_id for p in catalog.documents[BASE_DOC].passages} == {BASE_DOC}


def test_a_shared_vector_is_dropped_only_when_no_passage_uses_it(folder, cache):
    shutil.copy(_source(SECOND_DOC), folder)
    _run(folder, cache, FakeEmbedder())
    catalog = PolicyCatalog.load(folder)
    boundary = build_boundary(catalog)
    first = {
        text_hash(o.text)
        for p in catalog.documents[BASE_DOC].passages
        if (o := boundary.passage_input(p)).text
    }
    second = {
        text_hash(o.text)
        for p in catalog.documents[SECOND_DOC].passages
        if (o := boundary.passage_input(p)).text
    }
    shared, only_second = first & second, second - first
    assert shared and only_second
    (folder / f"{SECOND_DOC}.md").unlink()
    embedder = FakeEmbedder()
    _run(folder, cache, embedder)
    assert embedder.calls == []
    assert set(cache.get_many(shared)) == shared
    assert cache.get_many(only_second) == {}


# AC7: repeatable, resumable ingestion ---------------------------------------------


def test_second_run_with_no_changes_makes_no_calls(folder, cache):
    _run(folder, cache, FakeEmbedder())
    embedder = FakeEmbedder()
    _, stats = _run(folder, cache, embedder)
    assert embedder.calls == [] and stats.cache_hits > 0


def test_adding_a_document_embeds_only_its_new_texts(folder, cache):
    plan_before, _ = _run(folder, cache, FakeEmbedder())
    shutil.copy(_source(SECOND_DOC), folder)
    embedder = FakeEmbedder()
    plan_after, stats = _run(folder, cache, embedder)
    new_texts = set(plan_after.texts) - set(plan_before.texts)
    assert {text_hash(t) for t in embedder.calls} == new_texts
    assert stats.cache_hits == len(set(plan_after.texts) & set(plan_before.texts))


def test_changing_one_passage_re_embeds_only_that_passage(folder, cache):
    plan_before, _ = _run(folder, cache, FakeEmbedder())
    path = folder / f"{BASE_DOC}.md"
    text = path.read_text(encoding="utf-8")
    assert "within 60 days" in text
    path.write_text(text.replace("within 60 days", "within 61 days", 1), encoding="utf-8")
    embedder = FakeEmbedder()
    plan_after, _ = _run(folder, cache, embedder)
    assert len(embedder.calls) == 1 and "61 days" in embedder.calls[0]
    (removed,) = set(plan_before.texts) - set(plan_after.texts)
    assert cache.get(removed) is None  # the changed passage's old vector is dropped


def test_pruning_the_corpus_keeps_evaluation_vectors(folder, cache):
    _run(folder, cache, FakeEmbedder())
    boundary = build_boundary(PolicyCatalog.load(folder))
    questions = plan_questions([{"id": "q1", "question": "hail dinged the roof"}], boundary)
    embed_missing(questions.texts, cache, FakeEmbedder(), EVAL, labels=questions.case_hashes)
    (folder / f"{BASE_DOC}.md").unlink()
    _run(folder, cache, FakeEmbedder())
    assert set(cache.get_many(questions.texts)) == set(questions.texts)
    assert cache.counts()[CORPUS] == 0


def test_an_interrupted_run_keeps_what_it_stored_and_resumes(folder, cache):
    failing = FakeEmbedder(fail_reason="connection_failure", fail_times=0)
    working = FakeEmbedder()

    class StopsHalfway:
        model_id, dimensions, normalize = working.model_id, working.dimensions, True

        def __init__(self):
            self.calls = 0

        def embed(self, text):
            self.calls += 1
            return (working if self.calls <= 5 else failing).embed(text)

    plan, stats = _run(folder, cache, StopsHalfway())
    assert not stats.complete and stats.embedded == 5
    assert len(cache.get_many(plan.texts)) == 5  # stored as they arrived, not pruned
    resumed = FakeEmbedder()
    _, stats = _run(folder, cache, resumed)
    assert len(resumed.calls) == plan.unique_inputs - 5 and stats.complete


def test_throttling_backs_off_then_succeeds(folder, cache):
    sleeps: list[float] = []
    embedder = FakeEmbedder(fail_reason="throttled", fail_times=2)
    _, stats = _run(folder, cache, embedder, sleep=sleeps.append)
    assert sleeps == [1.0, 2.0] and stats.retries == 2 and stats.complete


def test_access_denied_stops_the_run(folder, cache):
    embedder = FakeEmbedder(fail_reason="access_denied")
    _, stats = _run(folder, cache, embedder)
    assert stats.stopped == "access_denied" and len(embedder.calls) == 1


def test_question_latency_counts_live_calls_only(folder, cache):
    boundary = build_boundary(PolicyCatalog.load(folder))
    cases = [
        {"id": "q1", "question": "hail dinged the roof"},
        {"id": "q2", "question": "how long to report damage"},
        {"id": "q3", "question": "hail  dinged the roof"},  # same sanitized input as q1
    ]
    plan = plan_questions(cases, boundary)
    ticks = iter(range(100))
    embedder = FakeEmbedder()
    stats = embed_missing(
        plan.texts, cache, embedder, EVAL, labels=plan.case_hashes, clock=lambda: next(ticks)
    )
    assert len(embedder.calls) == 2 and len(stats.latencies_ms) == 2  # one entry per call
    per_case = policy_ingest.case_latencies(stats, plan.case_hashes)
    assert set(per_case) == {"q1", "q2", "q3"} and per_case["q1"] == per_case["q3"]
    again = embed_missing(plan.texts, cache, FakeEmbedder(), EVAL, labels=plan.case_hashes)
    assert again.latencies_ms == {} and again.cache_hits == 2


def test_live_run_writes_a_record_without_passage_text(folder, tmp_path):
    settings = Settings(
        policy_documents_dir=folder, policy_vector_cache_path=tmp_path / "cache.sqlite3"
    )
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(
        json.dumps({"cases": [{"id": "q1", "question": "hail dinged the roof"}]}),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = live_run(
        settings,
        out,
        cases_path,
        reset=False,
        usd_per_1k=0.00002,
        as_of=date(2026, 12, 14),
        embedder=FakeEmbedder(),
        sleep=lambda s: None,
    )
    assert code == 0
    (record_path,) = out.glob("live-record-*.json")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["corpus_missing_after_run"] == record["questions_missing_after_run"] == 0
    assert record["corpus"]["embedded"] == record["unique_corpus_inputs"]
    assert record["question_latency_ms"]["measured_live_calls"] == 1
    assert record["estimated_cost_usd"] is not None
    raw = record_path.read_text(encoding="utf-8")
    assert "Coverage" not in raw and "hail dinged" not in raw
    assert (out / "missing-documents.md").is_file()


def test_dry_run_creates_no_client_and_reports_no_leaks(folder, tmp_path, monkeypatch, capsys):
    import boto3

    def fail(*args, **kwargs):
        raise AssertionError("dry run created an AWS client")

    monkeypatch.setattr(boto3, "client", fail)
    settings = Settings(
        policy_documents_dir=folder, policy_vector_cache_path=tmp_path / "cache.sqlite3"
    )
    cases_path = tmp_path / "cases.json"
    cases_path.write_text(
        json.dumps({"cases": [{"id": "q1", "question": "hail dinged the roof"}]}),
        encoding="utf-8",
    )
    code = policy_ingest.dry_run(settings, tmp_path / "out", cases_path)
    assert code == 0
    assert "known name, address or reference: 0" in capsys.readouterr().out
    assert (tmp_path / "out" / "dry-run" / "corpus-payloads.txt").is_file()


def test_out_folder_must_be_under_local(tmp_path):
    assert policy_ingest.main(["--out", str(tmp_path)]) == 2
