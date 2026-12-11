"""Amazon Bedrock adapter for the existing ModelGateway contract.

Every failure becomes a fallback ModelResult with a named reason; nothing raises to
the page. Credentials come only from the standard AWS environment chain and are
never read, stored or logged here.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any

from app.config import Settings
from app.modernization.contracts import ModelGateway, ModelRequest, ModelResult

logger = logging.getLogger("loss_desk.model_gateway")

PROVIDER = "bedrock"
CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 20
TOTAL_ATTEMPTS = 1

# Named fallback reasons (JV-04 acceptance criterion 3).
NOT_CONFIGURED = "not_configured"
MISSING_CREDENTIALS = "missing_credentials"
CONNECTION_FAILURE = "connection_failure"
TIMEOUT = "timeout"
THROTTLED = "throttled"
ACCESS_DENIED = "access_denied"
MALFORMED_RESPONSE = "malformed_response"
SERVICE_ERROR = "service_error"
UNEXPECTED_ERROR = "unexpected_error"
# The model stopped before finishing (stopReason "max_tokens"): the reply is incomplete.
OUTPUT_TRUNCATED = "output_truncated"
# A Bedrock guardrail or content filter replaced or blocked the reply.
CONTENT_FILTERED = "content_filtered"

_STOP_REASON_FALLBACKS = {
    "max_tokens": OUTPUT_TRUNCATED,
    "guardrail_intervened": CONTENT_FILTERED,
    "content_filtered": CONTENT_FILTERED,
}

_THROTTLING_CODES = frozenset(
    {"ThrottlingException", "TooManyRequestsException", "ServiceQuotaExceededException"}
)
_ACCESS_CODES = frozenset(
    {
        "AccessDeniedException",
        "UnrecognizedClientException",
        "ExpiredTokenException",
        "InvalidSignatureException",
    }
)

ClientFactory = Callable[[str], Any]


def default_client_factory(region: str) -> Any:
    """Create a bedrock-runtime client with short timeouts and a single attempt."""
    import boto3
    from botocore.config import Config

    # botocore logs request bodies (the prompt) at DEBUG; keep its loggers quieter.
    botocore_logger = logging.getLogger("botocore")
    botocore_logger.setLevel(max(logging.WARNING, botocore_logger.level))
    config = Config(
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        read_timeout=READ_TIMEOUT_SECONDS,
        retries={"total_max_attempts": TOTAL_ATTEMPTS, "mode": "standard"},
    )
    return boto3.client("bedrock-runtime", region_name=region, config=config)


def classify_error(exc: BaseException) -> str:
    """Map an SDK or parsing error to a named fallback reason."""
    from botocore import exceptions as bce

    credential_errors = (
        bce.NoCredentialsError,
        bce.PartialCredentialsError,
        bce.CredentialRetrievalError,
        bce.NoAuthTokenError,
        bce.SSOTokenLoadError,
        bce.UnauthorizedSSOTokenError,
        bce.ProfileNotFound,
    )
    if isinstance(exc, credential_errors):
        return MISSING_CREDENTIALS
    if isinstance(exc, bce.NoRegionError | bce.InvalidRegionError):
        return NOT_CONFIGURED
    if isinstance(exc, bce.ConnectTimeoutError | bce.ReadTimeoutError):
        return TIMEOUT
    if isinstance(exc, bce.ConnectionError | bce.HTTPClientError):
        return CONNECTION_FAILURE
    if isinstance(exc, bce.ClientError):
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _THROTTLING_CODES:
            return THROTTLED
        if code in _ACCESS_CODES:
            return ACCESS_DENIED
        return SERVICE_ERROR
    if isinstance(exc, bce.BotoCoreError):
        return SERVICE_ERROR
    if isinstance(exc, KeyError | TypeError | ValueError | IndexError):
        return MALFORMED_RESPONSE
    return UNEXPECTED_ERROR


class BedrockGateway:
    """ModelGateway over the Bedrock Runtime Converse API."""

    def __init__(
        self,
        model_id: str,
        region: str,
        *,
        client_factory: ClientFactory = default_client_factory,
        input_usd_per_1k: float | None = None,
        output_usd_per_1k: float | None = None,
    ) -> None:
        self.model_id = model_id.strip()
        self.region = region.strip()
        # Cost is estimated only when both prices are valid; otherwise it stays 0.0.
        self.input_usd_per_1k = _valid_price(input_usd_per_1k)
        self.output_usd_per_1k = _valid_price(output_usd_per_1k)
        self._client_factory = client_factory
        self._client: Any = None

    def complete(self, request: ModelRequest) -> ModelResult:
        if not self.model_id or not self.region:
            return self._fallback(NOT_CONFIGURED)
        try:
            if self._client is None:
                self._client = self._client_factory(self.region)
            response = self._client.converse(**self._converse_arguments(request))
            return self._parse(response)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a named fallback
            return self._fallback(classify_error(exc))

    def _converse_arguments(self, request: ModelRequest) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "modelId": self.model_id,
            "messages": [{"role": "user", "content": [{"text": request.input_text}]}],
            "inferenceConfig": {"maxTokens": request.max_output_units, "temperature": 0},
        }
        if request.instructions:
            arguments["system"] = [{"text": request.instructions}]
        return arguments

    def _parse(self, response: Any) -> ModelResult:
        blocks = response["output"]["message"]["content"]
        # Only a finished reply goes on to the output guard. A cut-off or filtered reply
        # is a named fallback, not a "did not pass safety checks" withholding.
        stop_reason = _STOP_REASON_FALLBACKS.get(response.get("stopReason"))
        if stop_reason is not None:
            usage = response.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            return self._fallback(
                stop_reason,
                input_units=_units(usage.get("inputTokens")),
                output_units=_units(usage.get("outputTokens")),
            )
        texts = [block["text"] for block in blocks if isinstance(block, dict) and "text" in block]
        if not texts or not all(isinstance(text, str) for text in texts):
            raise ValueError("response has no text content")
        usage = response["usage"]
        input_units = int(usage["inputTokens"])
        output_units = int(usage["outputTokens"])
        return ModelResult(
            provider=PROVIDER,
            model=self.model_id,
            output_text="".join(texts),
            input_units=input_units,
            output_units=output_units,
            estimated_cost_usd=self._cost(input_units, output_units),
            fallback_used=False,
        )

    def _cost(self, input_units: int, output_units: int) -> float:
        """Estimated on-demand cost in US dollars, or 0.0 ("not estimated") without prices.

        An estimate only: billing can differ for other service tiers, batch or prompt caching.
        """
        if self.input_usd_per_1k is None or self.output_usd_per_1k is None:
            return 0.0
        cost = input_units / 1000 * self.input_usd_per_1k
        cost += output_units / 1000 * self.output_usd_per_1k
        return round(cost, 10)

    def _fallback(self, reason: str, *, input_units: int = 0, output_units: int = 0) -> ModelResult:
        logger.warning("model_gateway provider=%s outcome=fallback reason=%s", PROVIDER, reason)
        return ModelResult(
            provider=PROVIDER,
            model=self.model_id,
            output_text="",
            input_units=input_units,
            output_units=output_units,
            # A cut-off reply still used tokens; every other fallback reports none.
            estimated_cost_usd=self._cost(input_units, output_units),
            fallback_used=True,
            fallback_reason=reason,
        )


def _units(value: Any) -> int:
    """Token count from a usage field, or 0 when it is missing or not a whole number."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _valid_price(value: Any) -> float | None:
    """A price per 1,000 tokens, or None when it is missing, not a number or negative."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def build_brief_gateway(
    settings: Settings,
    *,
    client_factory: ClientFactory = default_client_factory,
) -> ModelGateway | None:
    """Return the Claim Brief gateway, or None when no provider is configured.

    With provider "none" (the default) nothing is constructed and no AWS client exists.
    """
    provider = settings.model_provider.strip().lower()
    if provider == PROVIDER:
        return BedrockGateway(
            settings.bedrock_model_id,
            settings.aws_region,
            client_factory=client_factory,
            input_usd_per_1k=settings.bedrock_input_usd_per_1k,
            output_usd_per_1k=settings.bedrock_output_usd_per_1k,
        )
    if provider not in ("", "none"):
        logger.warning("model_gateway unknown provider ignored; AI answers are off")
    return None
