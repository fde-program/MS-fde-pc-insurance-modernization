"""T2 AC3, AC4: the embedding contract, the Titan V2 adapter and vector validation."""

from __future__ import annotations

import json
import math
import os

import pytest
from botocore import exceptions as bce

from app.modernization import bedrock
from app.modernization.bedrock import Route
from app.modernization.contracts import Embedder
from app.modernization.embeddings import (
    DIMENSIONS,
    EMPTY_INPUT,
    MAX_INPUT_CHARS,
    PRIVACY_BLOCKED,
    TITAN_V2_MODEL_ID,
    TitanEmbedder,
    VectorError,
    validate_vector,
)
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, FakeEmbedder, RecordingFactory


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


def _embedder(factory, check=lambda text: True) -> TitanEmbedder:
    return TitanEmbedder(
        REGION, route=Route(GATEWAY_ENDPOINT), outbound_check=check, client_factory=factory
    )


def test_titan_request_uses_v2_with_512_normalised_dimensions():
    factory = RecordingFactory(tokens=11)
    result = _embedder(factory).embed("windstorm or hail deductible")
    (call,) = factory.invocations
    assert call["modelId"] == TITAN_V2_MODEL_ID == "amazon.titan-embed-text-v2:0"
    assert json.loads(call["body"]) == {
        "inputText": "windstorm or hail deductible",
        "dimensions": 512,
        "normalize": True,
    }
    assert call["contentType"] == call["accept"] == "application/json"
    assert not result.fallback_used
    assert len(result.vector) == DIMENSIONS and result.input_units == 11
    assert result.model == TITAN_V2_MODEL_ID


def test_adapter_and_fake_satisfy_the_contract():
    embedders: list[Embedder] = [_embedder(RecordingFactory()), FakeEmbedder()]
    for embedder in embedders:
        assert callable(embedder.embed)
        assert (embedder.model_id, embedder.dimensions, embedder.normalize) == (
            TITAN_V2_MODEL_ID,
            512,
            True,
        )


@pytest.mark.parametrize(
    "embedding",
    [
        [0.1] * 511,
        [0.0] * 512,
        [2.0] + [0.0] * 511,
        [float("nan")] + [0.0] * 511,
        "not a vector",
        [True] + [0.0] * 511,
    ],
)
def test_malformed_vectors_fall_back(embedding):
    result = _embedder(RecordingFactory(embedding=embedding)).embed("windstorm")
    assert result.fallback_used and result.fallback_reason == "malformed_response"
    assert result.vector == ()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (bce.ClientError({"Error": {"Code": "ThrottlingException"}}, "InvokeModel"), "throttled"),
        (
            bce.ClientError({"Error": {"Code": "AccessDeniedException"}}, "InvokeModel"),
            "access_denied",
        ),
        (bce.ReadTimeoutError(endpoint_url=GATEWAY_ENDPOINT), "timeout"),
        (bce.EndpointConnectionError(endpoint_url=GATEWAY_ENDPOINT), "connection_failure"),
        (bce.NoCredentialsError(), "missing_credentials"),
        (RuntimeError("synthetic"), "unexpected_error"),
    ],
)
def test_failures_map_to_named_reasons_and_never_raise(error, reason):
    class Failing:
        meta = type("Meta", (), {"endpoint_url": GATEWAY_ENDPOINT})()

        def invoke_model(self, **kwargs):
            raise error

    result = _embedder(lambda region, endpoint_url=None: Failing()).embed("windstorm")
    assert result.fallback_used and result.fallback_reason == reason


def test_privacy_check_failure_blocks_before_any_client():
    factory = RecordingFactory()
    result = _embedder(factory, check=lambda text: False).embed("Riley North")
    assert result.fallback_reason == PRIVACY_BLOCKED
    assert factory.calls == []


def test_a_raising_privacy_check_fails_closed():
    def broken(text):
        raise RuntimeError("identity source unavailable")

    factory = RecordingFactory()
    assert _embedder(factory, check=broken).embed("windstorm").fallback_reason == PRIVACY_BLOCKED
    assert factory.calls == []


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_input_is_refused(text):
    factory = RecordingFactory()
    assert _embedder(factory).embed(text).fallback_reason == EMPTY_INPUT
    assert factory.calls == []


def test_oversized_input_is_refused():
    factory = RecordingFactory()
    result = _embedder(factory).embed("x" * (MAX_INPUT_CHARS + 1))
    assert result.fallback_reason == PRIVACY_BLOCKED and factory.calls == []


def test_client_is_created_once():
    factory = RecordingFactory()
    embedder = _embedder(factory)
    embedder.embed("one")
    embedder.embed("two")
    assert len(factory.calls) == 1 and len(factory.invocations) == 2


@pytest.mark.parametrize("scale", [0.99, 1.0, 1.01])
def test_norm_within_bounds_is_accepted(scale):
    vector = [scale] + [0.0] * 511
    assert validate_vector(vector) == tuple(vector)


@pytest.mark.parametrize("scale", [0.98, 1.02])
def test_norm_outside_bounds_is_rejected(scale):
    with pytest.raises(VectorError):
        validate_vector([scale] + [0.0] * 511)


def test_infinite_values_are_rejected():
    with pytest.raises(VectorError):
        validate_vector([math.inf] + [0.0] * 511)


def test_fallback_log_names_the_reason_but_never_the_text(caplog):
    _embedder(RecordingFactory(), check=lambda text: False).embed("synthetic-private-marker")
    assert "privacy_blocked" in caplog.text
    assert "synthetic-private-marker" not in caplog.text


def test_embedding_uses_the_week_1_error_classifier():
    assert bedrock.classify_error(bedrock.EndpointMismatchError("x")) == "not_configured"
