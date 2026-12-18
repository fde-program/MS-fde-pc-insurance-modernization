"""Titan Text Embeddings V2 adapter for the Embedder contract (T2).

Every call goes through the FDE gateway (``resolve_route(require_gateway=True)``) and
through the shared privacy check passed in as ``outbound_check``. Failures become a
fallback EmbeddingResult with a named reason; nothing raises to the caller. Text and
vectors are never logged.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.config import Settings
from app.modernization.bedrock import (
    MALFORMED_RESPONSE,
    NOT_CONFIGURED,
    ClientFactory,
    Route,
    classify_error,
    create_client,
    default_client_factory,
    resolve_route,
)
from app.modernization.contracts import EmbeddingResult

logger = logging.getLogger("loss_desk.embeddings")

PROVIDER = "bedrock"
TITAN_V2_MODEL_ID = "amazon.titan-embed-text-v2:0"
DIMENSIONS = 512
NORMALIZE = True
NORM_MIN = 0.99
NORM_MAX = 1.01
# Titan V2 accepts up to 50,000 characters; passages are at most about 1,000 and
# questions 300, so anything longer is a bug and is refused before the call.
MAX_INPUT_CHARS = 2_000

# Named fallback reasons added for embeddings. The rest come from bedrock.py.
PRIVACY_BLOCKED = "privacy_blocked"
EMPTY_INPUT = "empty_input"

# Bump when the text sent for embedding is built differently (heading path, lead-in,
# separators). Part of the cache's index version.
EMBEDDING_INPUT_VERSION = "input-1"


class VectorError(ValueError):
    """A vector does not match the index: wrong length, not finite or not normalised."""


def validate_vector(values: Sequence[Any], dimensions: int = DIMENSIONS) -> tuple[float, ...]:
    """Return the vector as floats, or raise VectorError (AC4: length, finite, norm)."""
    if isinstance(values, str | bytes) or len(values) != dimensions:
        raise VectorError("vector has the wrong length")
    vector: list[float] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise VectorError("vector holds a value that is not a number")
        number = float(value)
        if not math.isfinite(number):
            raise VectorError("vector holds a value that is not finite")
        vector.append(number)
    norm = math.sqrt(sum(v * v for v in vector))
    if not NORM_MIN <= norm <= NORM_MAX:
        raise VectorError("vector is not normalised")
    return tuple(vector)


@dataclass(frozen=True, slots=True)
class CacheKey:
    """What a stored vector is valid for. Any difference rejects the whole cache."""

    model_id: str
    dimensions: int
    normalize: bool
    index_version: str

    def as_dict(self) -> dict[str, str]:
        return {
            "model_id": self.model_id,
            "dimensions": str(self.dimensions),
            "normalize": "true" if self.normalize else "false",
            "index_version": self.index_version,
        }


class TitanEmbedder:
    """Embedder over Bedrock InvokeModel with amazon.titan-embed-text-v2:0."""

    def __init__(
        self,
        region: str,
        *,
        route: Route,
        outbound_check: Callable[[str], bool],
        client_factory: ClientFactory = default_client_factory,
        model_id: str = TITAN_V2_MODEL_ID,
        dimensions: int = DIMENSIONS,
    ) -> None:
        self.region = region.strip()
        self.route = route
        self.model_id = model_id
        self.dimensions = dimensions
        self.normalize = NORMALIZE
        self._outbound_check = outbound_check
        self._client_factory = client_factory
        self._client: Any = None

    def embed(self, text: str) -> EmbeddingResult:
        # Order matters: no client is created unless routing and privacy both pass.
        if self.route.error:
            return self._fallback(self.route.error)
        if self.route.endpoint_url is None or not self.region:
            return self._fallback(NOT_CONFIGURED)
        if not isinstance(text, str) or not text.strip():
            return self._fallback(EMPTY_INPUT)
        if len(text) > MAX_INPUT_CHARS or not self._safe(text):
            return self._fallback(PRIVACY_BLOCKED)
        try:
            if self._client is None:
                self._client = create_client(
                    self._client_factory, self.region, self.route.endpoint_url
                )
            response = self._client.invoke_model(
                modelId=self.model_id,
                body=json.dumps(
                    {"inputText": text, "dimensions": self.dimensions, "normalize": True}
                ),
                contentType="application/json",
                accept="application/json",
            )
            payload = json.loads(response["body"].read())
            vector = validate_vector(payload["embedding"], self.dimensions)
            tokens = payload.get("inputTextTokenCount", 0)
            units = tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else 0
        except VectorError:
            return self._fallback(MALFORMED_RESPONSE)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a named fallback
            return self._fallback(classify_error(exc))
        return EmbeddingResult(
            provider=PROVIDER,
            model=self.model_id,
            vector=vector,
            input_units=max(units, 0),
            fallback_used=False,
        )

    def _safe(self, text: str) -> bool:
        try:
            return bool(self._outbound_check(text))
        except Exception:  # noqa: BLE001 - a failing check fails closed
            return False

    def _fallback(self, reason: str) -> EmbeddingResult:
        logger.warning("embedding provider=%s outcome=fallback reason=%s", PROVIDER, reason)
        return EmbeddingResult(
            provider=PROVIDER,
            model=self.model_id,
            vector=(),
            input_units=0,
            fallback_used=True,
            fallback_reason=reason,
        )


def build_embedder(
    settings: Settings,
    *,
    outbound_check: Callable[[str], bool],
    client_factory: ClientFactory = default_client_factory,
) -> TitanEmbedder:
    """The Week 2 embedder. It is always gateway-only; without one every call falls back."""
    return TitanEmbedder(
        settings.aws_region,
        route=resolve_route(settings, require_gateway=True),
        outbound_check=outbound_check,
        client_factory=client_factory,
    )
