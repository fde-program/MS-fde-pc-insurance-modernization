"""Shared fakes for the Week 2 policy search tests. No network, no credentials."""

from __future__ import annotations

import hashlib
import io
import json
import math
from types import SimpleNamespace

from app.modernization.contracts import EmbeddingResult
from app.modernization.embeddings import DIMENSIONS, TITAN_V2_MODEL_ID
from app.modernization.policy_retrieval import tokenize

GATEWAY_BASE = "https://gateway.example.test/fde"
GATEWAY_ENDPOINT = "https://gateway.example.test/fde/bedrock"
REGION = "us-east-1"


def unit_vector(seed: str, dimensions: int = DIMENSIONS) -> tuple[float, ...]:
    """A deterministic normalised vector."""
    values = [0.0] * dimensions
    values[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % dimensions] = 1.0
    return tuple(values)


def fake_vector(text: str, dimensions: int = DIMENSIONS) -> tuple[float, ...]:
    """Normalised hashed bag of words: texts that share words get a positive dot product."""
    values = [0.0] * dimensions
    for token in tokenize(text) or ["empty"]:
        values[int(hashlib.sha256(token.encode()).hexdigest(), 16) % dimensions] += 1.0
    norm = math.sqrt(sum(v * v for v in values))
    return tuple(v / norm for v in values)


class FakeEmbedder:
    """Counts calls; can fail with a named reason for the first ``fail_times`` calls."""

    def __init__(
        self,
        *,
        model_id: str = TITAN_V2_MODEL_ID,
        dimensions: int = DIMENSIONS,
        fail_reason: str = "",
        fail_times: int = 0,
        vector_for=fake_vector,
    ) -> None:
        self.model_id = model_id
        self.dimensions = dimensions
        self.normalize = True
        self.calls: list[str] = []
        self._fail_reason = fail_reason
        self._fail_times = fail_times
        self._vector_for = vector_for

    def embed(self, text: str) -> EmbeddingResult:
        self.calls.append(text)
        if self._fail_reason and (self._fail_times == 0 or len(self.calls) <= self._fail_times):
            return EmbeddingResult("fake", self.model_id, (), 0, True, self._fail_reason)
        vector = self._vector_for(text)
        return EmbeddingResult("fake", self.model_id, vector, len(text.split()), False)


class FakeBedrockClient:
    """Stands in for a bedrock-runtime client; records every call's arguments."""

    def __init__(self, endpoint_url: str | None, *, embedding=None, tokens: int = 7) -> None:
        self.meta = SimpleNamespace(endpoint_url=endpoint_url or "https://bedrock.default.test")
        self.invocations: list[dict] = []
        self.conversations: list[dict] = []
        self._embedding = embedding
        self._tokens = tokens

    def invoke_model(self, **kwargs):
        self.invocations.append(kwargs)
        text = json.loads(kwargs["body"])["inputText"]
        embedding = self._embedding if self._embedding is not None else list(fake_vector(text))
        payload = {"embedding": embedding, "inputTextTokenCount": self._tokens}
        return {"body": io.BytesIO(json.dumps(payload).encode())}

    def converse(self, **kwargs):
        self.conversations.append(kwargs)
        return {
            "output": {"message": {"content": [{"text": "{}"}]}},
            "usage": {"inputTokens": 3, "outputTokens": 1},
            "stopReason": "end_turn",
        }


class RecordingFactory:
    """A client factory that records how it was called and returns fake clients."""

    def __init__(self, *, endpoint_override: str | None = None, **client_options) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.clients: list[FakeBedrockClient] = []
        self._override = endpoint_override
        self._options = client_options

    def __call__(self, region: str, endpoint_url: str | None = None):
        self.calls.append((region, endpoint_url))
        client = FakeBedrockClient(self._override or endpoint_url, **self._options)
        self.clients.append(client)
        return client

    @property
    def invocations(self) -> list[dict]:
        return [call for client in self.clients for call in client.invocations]
