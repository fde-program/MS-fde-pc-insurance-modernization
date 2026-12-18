"""T2 AC7 pre-live safeguards: gateway status codes and repeated failures.

The FDE gateway can answer with a bare HTTP status and no AWS error type. A 429 must
back off like a throttle, a 401 or 403 must stop the run at once, and any reason that
keeps failing must stop the run instead of being tried for every remaining input.
No network and no credentials.
"""

from __future__ import annotations

import os

import pytest
from botocore import exceptions as bce

from app.modernization import bedrock
from app.modernization.bedrock import Route
from app.modernization.contracts import EmbeddingResult
from app.modernization.embeddings import TITAN_V2_MODEL_ID, TitanEmbedder
from app.modernization.policy_retrieval import CACHE_KEY, INDEX_VERSION
from app.modernization.vector_cache import CORPUS, VectorCache, text_hash
from scripts.policy_ingest import (
    MAX_ATTEMPTS,
    STOP_AFTER_CONSECUTIVE,
    embed_missing,
)
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, RecordingFactory, fake_vector


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def cache(tmp_path) -> VectorCache:
    return VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)


def _client_error(status: int, code: str = "") -> bce.ClientError:
    response = {
        "Error": {"Code": code, "Message": ""},
        "ResponseMetadata": {"HTTPStatusCode": status},
    }
    return bce.ClientError(response, "InvokeModel")


def _texts(count: int) -> dict[str, str]:
    texts = [f"synthetic passage number {i}" for i in range(count)]
    return {text_hash(t): t for t in texts}


class Scripted:
    """An embedder whose outcomes, call by call, are given up front ("ok" or a reason)."""

    model_id, dimensions, normalize = TITAN_V2_MODEL_ID, 512, True

    def __init__(self, outcomes: list[str], then: str = "ok") -> None:
        self.outcomes = list(outcomes)
        self.then = then
        self.calls: list[str] = []

    def embed(self, text: str) -> EmbeddingResult:
        self.calls.append(text)
        outcome = self.outcomes.pop(0) if self.outcomes else self.then
        if outcome == "ok":
            return EmbeddingResult("fake", self.model_id, fake_vector(text), 3, False)
        return EmbeddingResult("fake", self.model_id, (), 0, True, outcome)


# Bare gateway statuses ------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        (429, "", "throttled"),
        (429, "429", "throttled"),  # botocore's code when the body is not AWS JSON
        (401, "", "access_denied"),
        (403, "", "access_denied"),
        (403, "Forbidden", "access_denied"),
        (500, "", "service_error"),
        (400, "", "service_error"),
    ],
)
def test_a_bare_gateway_status_is_classified_by_its_http_code(status, code, reason):
    assert bedrock.classify_error(_client_error(status, code)) == reason


@pytest.mark.parametrize(
    ("code", "reason"),
    [("ThrottlingException", "throttled"), ("AccessDeniedException", "access_denied")],
)
def test_an_aws_error_type_still_wins_over_the_status(code, reason):
    assert bedrock.classify_error(_client_error(400, code)) == reason


def test_a_client_error_without_response_metadata_is_a_service_error():
    error = bce.ClientError({"Error": {"Code": "Boom"}}, "InvokeModel")
    assert bedrock.classify_error(error) == "service_error"


@pytest.mark.parametrize(("status", "reason"), [(429, "throttled"), (403, "access_denied")])
def test_the_titan_adapter_reports_a_bare_status_as_its_reason(status, reason):
    factory = RecordingFactory()
    embedder = TitanEmbedder(
        REGION, route=Route(GATEWAY_ENDPOINT), outbound_check=lambda t: True, client_factory=factory
    )
    embedder.embed("prime the client")
    factory.clients[0].invoke_model = lambda **kwargs: (_ for _ in ()).throw(_client_error(status))
    result = embedder.embed("windstorm deductible")
    assert result.fallback_used and result.fallback_reason == reason


# Stopping ---------------------------------------------------------------------------


def test_access_denied_stops_at_once_and_keeps_what_was_stored(cache):
    texts = _texts(10)
    embedder = Scripted(["ok", "ok", "access_denied"])
    stats = embed_missing(texts, cache, embedder, CORPUS, sleep=lambda s: None)
    assert stats.stopped == "access_denied" and len(embedder.calls) == 3
    assert stats.embedded == 2 and len(cache.get_many(texts)) == 2


def test_five_failures_in_a_row_for_one_reason_stop_the_run(cache):
    texts = _texts(20)
    embedder = Scripted([], then="service_error")
    stats = embed_missing(texts, cache, embedder, CORPUS)
    assert len(embedder.calls) == STOP_AFTER_CONSECUTIVE == 5
    assert stats.stopped == "consecutive_service_error"
    assert stats.failures == {"service_error": 5} and not stats.complete


def test_four_failures_then_a_success_do_not_stop_the_run(cache):
    texts = _texts(12)
    embedder = Scripted(["timeout"] * 4 + ["ok"] + ["timeout"] * 4)
    stats = embed_missing(texts, cache, embedder, CORPUS)
    assert not stats.stopped and len(embedder.calls) == 12
    assert stats.failures == {"timeout": 8} and stats.embedded == 4


def test_failures_for_different_reasons_do_not_add_up(cache):
    texts = _texts(10)
    embedder = Scripted(["timeout", "service_error"] * 5)
    stats = embed_missing(texts, cache, embedder, CORPUS)
    assert not stats.stopped and len(embedder.calls) == 10


def test_throttling_keeps_its_retry_limit_and_counts_once_per_input(cache):
    texts = _texts(10)
    sleeps: list[float] = []
    embedder = Scripted([], then="throttled")
    stats = embed_missing(texts, cache, embedder, CORPUS, sleep=sleeps.append)
    assert len(embedder.calls) == STOP_AFTER_CONSECUTIVE * MAX_ATTEMPTS == 30
    assert sleeps == [1.0, 2.0, 4.0, 8.0, 16.0] * STOP_AFTER_CONSECUTIVE
    assert stats.retries == 25 and stats.failures == {"throttled": 5}
    assert stats.stopped == "consecutive_throttled"


def test_a_run_stopped_by_repeated_failures_resumes_without_repeating_stored_work(cache):
    texts = _texts(10)
    first = Scripted(["ok", "ok", "ok"], then="connection_failure")
    stats = embed_missing(texts, cache, first, CORPUS)
    assert stats.stopped == "consecutive_connection_failure" and stats.embedded == 3
    resumed = Scripted([])
    stats = embed_missing(texts, cache, resumed, CORPUS)
    assert len(resumed.calls) == 7 and stats.cache_hits == 3 and stats.complete


# AC6: this change touches no embedding input --------------------------------------


def test_the_index_version_is_unchanged_by_the_failure_handling():
    assert INDEX_VERSION == "chunks-1+privacy-3+input-1"
