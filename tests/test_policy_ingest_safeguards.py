"""Pre-ingestion safeguards: input checks before reset (F03), identity source
availability (F07) and live evidence that survives an interruption (F04).

Fake embedder only; no network and no credentials.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import date
from pathlib import Path

import pytest

from app.config import FIXTURES_DIR, Settings
from app.modernization.policy_privacy import fixture_mirror_identities
from app.modernization.policy_retrieval import CACHE_KEY
from app.modernization.vector_cache import CORPUS, EVAL, VectorCache
from scripts import policy_ingest
from scripts.policy_ingest import InputError, live_run, load_cases
from tests.policy_fakes import FakeEmbedder, unit_vector

SOURCE = Settings().policy_documents_dir
BASE_DOC = "JVM-DOC-HO-19307-2025"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def folder(tmp_path) -> Path:
    target = tmp_path / "docs"
    target.mkdir()
    shutil.copy(next(SOURCE.rglob(f"{BASE_DOC}.md")), target)
    return target


@pytest.fixture
def cases_path(tmp_path) -> Path:
    path = tmp_path / "cases.json"
    cases = [
        {"id": "q1", "question": "hail dinged the roof"},
        {"id": "q2", "question": "hail  dinged the roof"},
        {"id": "q3", "question": "how long to report damage"},
    ]
    path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    return path


def _settings(folder: Path, tmp_path: Path) -> Settings:
    return Settings(policy_documents_dir=folder, policy_vector_cache_path=tmp_path / "c.sqlite3")


def _live(settings, out, cases_path, embedder, **kwargs):
    return live_run(
        settings,
        out,
        cases_path,
        reset=kwargs.pop("reset", False),
        usd_per_1k=None,
        as_of=date(2026, 12, 14),
        embedder=embedder,
        sleep=lambda s: None,
        **kwargs,
    )


def _seed_cache(path: Path) -> VectorCache:
    cache = VectorCache(path, CACHE_KEY)
    cache.put("a" * 64, unit_vector("a"), 1, CORPUS)
    cache.put("b" * 64, unit_vector("b"), 1, EVAL)
    return cache


# F03: inputs are checked before anything is reset, sent or pruned -------------------


@pytest.mark.parametrize("content", [None, "not json", '{"cases": []}', '{"cases": [{"id": "x"}]}'])
def test_unusable_evaluation_cases_are_rejected(tmp_path, content):
    path = tmp_path / "cases.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    with pytest.raises(InputError):
        load_cases(path)


def test_empty_catalog_stops_before_reset_or_calls(tmp_path, cases_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    settings = _settings(empty, tmp_path)
    cache = _seed_cache(settings.policy_vector_cache_path)
    embedder = FakeEmbedder()
    assert _live(settings, tmp_path / "out", cases_path, embedder, reset=True) == 2
    assert embedder.calls == []
    assert cache.counts()["vectors"] == 2  # the reset never ran


def test_missing_cases_stop_before_reset_or_calls(folder, tmp_path):
    settings = _settings(folder, tmp_path)
    cache = _seed_cache(settings.policy_vector_cache_path)
    embedder = FakeEmbedder()
    code = _live(settings, tmp_path / "out", tmp_path / "missing.json", embedder, reset=True)
    assert code == 2 and embedder.calls == []
    assert cache.counts()["vectors"] == 2


def test_dry_run_reports_not_ready_inputs(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    code = policy_ingest.dry_run(_settings(empty, tmp_path), tmp_path / "out", tmp_path / "x")
    assert code == 1
    err = capsys.readouterr().err
    assert "no valid document" in err and "evaluation cases" in err


def test_a_stopped_corpus_phase_prunes_nothing(folder, tmp_path, cases_path):
    settings = _settings(folder, tmp_path)
    cache = _seed_cache(settings.policy_vector_cache_path)
    embedder = FakeEmbedder(fail_reason="access_denied")
    assert _live(settings, tmp_path / "out", cases_path, embedder) == 1
    assert len(embedder.calls) == 1
    # Neither phase finished, so neither owner's unrelated vectors were pruned.
    assert set(cache.get_many(["a" * 64, "b" * 64])) == {"a" * 64, "b" * 64}
    (record_path,) = (tmp_path / "out").glob("live-record-*.json")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["questions_phase_ran"] is False and record["corpus"]["stopped"]


def test_an_interrupted_run_writes_its_record_and_prunes_nothing(folder, tmp_path, cases_path):
    settings = _settings(folder, tmp_path)
    cache = _seed_cache(settings.policy_vector_cache_path)
    working = FakeEmbedder()

    class Interrupted:
        model_id, dimensions, normalize = working.model_id, working.dimensions, True

        def __init__(self):
            self.calls = 0

        def embed(self, text):
            self.calls += 1
            if self.calls > 3:
                raise KeyboardInterrupt
            return working.embed(text)

    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        _live(settings, out, cases_path, Interrupted())
    (record_path,) = out.glob("live-record-*.json")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["interrupted"] is True and record["corpus"]["embedded"] == 3
    assert set(cache.get_many(["a" * 64, "b" * 64])) == {"a" * 64, "b" * 64}
    journal = (out / "live-journal.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(journal) == 3


def test_a_complete_run_prunes_each_phase_and_is_complete(folder, tmp_path, cases_path):
    settings = _settings(folder, tmp_path)
    cache = _seed_cache(settings.policy_vector_cache_path)
    assert _live(settings, tmp_path / "out", cases_path, FakeEmbedder()) == 0
    assert cache.get_many(["a" * 64, "b" * 64]) == {}  # stale vectors of both owners


# F04: live evidence ------------------------------------------------------------------


def test_journal_holds_metadata_per_call_and_no_text(folder, tmp_path, cases_path):
    out = tmp_path / "out"
    assert _live(_settings(folder, tmp_path), out, cases_path, FakeEmbedder()) == 0
    lines = [json.loads(x) for x in (out / "live-journal.jsonl").read_text("utf-8").splitlines()]
    assert lines and all(
        set(entry)
        == {"run", "at", "owner", "hash", "cases", "attempt", "outcome", "tokens", "latency_ms"}
        for entry in lines
    )
    raw = (out / "live-journal.jsonl").read_text(encoding="utf-8")
    assert "hail" not in raw and "Coverage" not in raw and "JVM" not in raw
    eval_lines = [entry for entry in lines if entry["owner"] == EVAL]
    assert len(eval_lines) == 2  # q1 and q2 share one sanitized input: one call
    assert sorted(c for entry in eval_lines for c in entry["cases"]) == ["q1", "q2", "q3"]


def test_record_counts_one_measurement_per_call(folder, tmp_path, cases_path):
    out = tmp_path / "out"
    _live(_settings(folder, tmp_path), out, cases_path, FakeEmbedder())
    (record_path,) = out.glob("live-record-*.json")
    latency = json.loads(record_path.read_text(encoding="utf-8"))["question_latency_ms"]
    assert latency["measured_live_calls"] == 2
    assert set(latency["per_case"]) == {"q1", "q2", "q3"}
    assert latency["per_case"]["q1"] == latency["per_case"]["q2"]


# F07: identity sources -----------------------------------------------------------------


def test_missing_polaris_folder_is_not_a_complete_source(tmp_path):
    assert fixture_mirror_identities(tmp_path / "missing") is None
    empty = tmp_path / "empty"
    empty.mkdir()
    assert fixture_mirror_identities(empty) is None


@pytest.mark.parametrize(
    "content",
    ["H|POLEXTR|0099|20261028T021000Z|0\nT|0\n", "P|JVM-HO-1|||01012026\n"],
)
def test_extract_without_usable_policy_rows_is_not_complete(tmp_path, content):
    (tmp_path / "extract_0099.psv").write_text(content, encoding="utf-8")
    assert fixture_mirror_identities(tmp_path) is None


def test_fixture_extracts_are_a_complete_source():
    rows = fixture_mirror_identities(FIXTURES_DIR / "polaris")
    assert rows is not None and ("Cassidy Rowe", "9 BIRCHLIGHT BEND, CEDAR REACH, WA") in rows


def test_live_run_refuses_incomplete_identities(folder, tmp_path, cases_path, monkeypatch):
    monkeypatch.setattr(policy_ingest, "FIXTURES_DIR", tmp_path / "no-fixtures")
    embedder = FakeEmbedder()
    assert _live(_settings(folder, tmp_path), tmp_path / "out", cases_path, embedder) == 2
    assert embedder.calls == []
