"""Amazon Bedrock adapter for the existing ModelGateway contract.

Every failure becomes a fallback ModelResult with a named reason; nothing raises to
the page. Credentials come only from the standard AWS environment chain and are
never read, stored or logged here.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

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
# Week 3 (NR-02): the reply asks for a tool although none was offered. A security stop.
UNEXPECTED_TOOL_REQUEST = "unexpected_tool_request"

# The only reasons a Week 3 run may retry (once): nothing was answered, and the cause
# is transient. A security stop or an invalid answer is never retried.
RETRYABLE_REASONS = frozenset({THROTTLED, SERVICE_ERROR, CONNECTION_FAILURE})

# Week 3 accepts only a reply that finished normally; a missing or unknown stop reason
# is a malformed response.
_COMPLETED_STOP_REASONS = frozenset({"end_turn", "stop_sequence"})
# Week 3 calls a provider error transient only when it is positively known to be.
_TRANSIENT_CODES = frozenset(
    {"InternalServerException", "ServiceUnavailableException", "ModelNotReadyException"}
)
_TRANSIENT_STATUSES = frozenset({500, 502, 503})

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

# Called as factory(region) without a gateway, as in Week 1, and as
# factory(region, endpoint_url=...) when the FDE gateway is configured.
ClientFactory = Callable[..., Any]

# The Bedrock API key variable. Only its presence is checked; its value is never read
# into settings, stored or logged.
BEARER_TOKEN_ENV = "AWS_BEARER_TOKEN_BEDROCK"  # noqa: S105 - a variable name, not a value
GATEWAY_PATH = "/bedrock"
_AWS_HOST_SUFFIXES = ("amazonaws.com", "amazonaws.com.cn", "api.aws")


@dataclass(frozen=True, slots=True)
class Route:
    """Where Bedrock calls may go: the gateway endpoint, the SDK default (None), or nowhere.

    ``error`` is a named fallback reason; when it is set no client may be created.
    """

    endpoint_url: str | None
    error: str = ""


def bearer_token_present(environ: Mapping[str, str] | None = None) -> bool:
    """True when the Bedrock API key variable is set. Presence only; the value is not kept."""
    source = os.environ if environ is None else environ
    return bool(source.get(BEARER_TOKEN_ENV, "").strip())


def gateway_endpoint(base_url: str) -> str | None:
    """``<base>/bedrock`` for a valid https base URL, or None when the URL is not acceptable.

    Rejected: any scheme other than https, no host, credentials in the URL, a query
    string or a fragment.
    """
    try:
        parts = urlsplit(base_url.strip())
        port = parts.port  # raises ValueError for a malformed port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    # The gateway must not be an AWS service endpoint itself (for example the default
    # bedrock-runtime host), or "gateway configured" would still mean a direct AWS call.
    if parts.hostname.lower().rstrip(".").endswith(_AWS_HOST_SUFFIXES):
        return None
    host = parts.hostname + (f":{port}" if port else "")
    path = parts.path.rstrip("/")
    return f"https://{host}{path}{GATEWAY_PATH}"


def is_gateway_endpoint(endpoint_url: str) -> bool:
    """True when the URL is exactly what ``gateway_endpoint`` builds from some base URL."""
    url = endpoint_url.strip().rstrip("/")
    if not url.endswith(GATEWAY_PATH):
        return False
    return gateway_endpoint(url[: -len(GATEWAY_PATH)]) == url


def resolve_route(
    settings: Settings,
    *,
    require_gateway: bool,
    environ: Mapping[str, str] | None = None,
) -> Route:
    """Decide where Bedrock calls go, before any client exists.

    - A configured gateway URL must be valid https; otherwise nothing is called.
    - With the Bedrock API key set and no gateway, nothing is called: the key is the
      FDE gateway key and must not reach the default AWS endpoint.
    - Week 2 embedding calls (``require_gateway``) always need the gateway, so an
      ambient AWS credential chain cannot send them to AWS directly.
    - Otherwise (Week 1 Claim Brief, no key, no gateway) the SDK default is used as before.
    """
    base = settings.fde_gateway_base_url.strip()
    if base:
        endpoint = gateway_endpoint(base)
        return Route(endpoint) if endpoint else Route(None, NOT_CONFIGURED)
    if require_gateway or bearer_token_present(environ):
        return Route(None, NOT_CONFIGURED)
    return Route(None)


class EndpointMismatchError(RuntimeError):
    """The client would call somewhere other than the configured gateway."""


def create_client(factory: ClientFactory, region: str, endpoint_url: str | None) -> Any:
    """Create a client through the factory and check its endpoint before the first call.

    Every Bedrock client in the app is created here, whatever built the gateway, so a
    directly constructed gateway or a manual script cannot reach the default AWS
    endpoint while the FDE key is set.
    """
    if endpoint_url is None:
        if bearer_token_present():
            raise EndpointMismatchError("the FDE key is set but no gateway endpoint is")
        return factory(region)
    # A hand-built Route gets the same checks as the gateway setting: https, no AWS
    # host, no credentials, query or fragment, and the gateway's /bedrock path.
    if not is_gateway_endpoint(endpoint_url):
        raise EndpointMismatchError("the endpoint is not an acceptable gateway endpoint")
    client = factory(region, endpoint_url=endpoint_url)
    resolved = str(getattr(getattr(client, "meta", None), "endpoint_url", "") or "")
    if resolved.rstrip("/") != endpoint_url.rstrip("/"):
        raise EndpointMismatchError("client endpoint does not match the configured gateway")
    return client


def default_client_factory(region: str, endpoint_url: str | None = None) -> Any:
    """Create a bedrock-runtime client with short timeouts and a single attempt.

    With ``endpoint_url`` (the FDE gateway) the client is pinned to it, and
    AWS_ENDPOINT_URL / AWS_ENDPOINT_URL_BEDROCK_RUNTIME and config-file endpoints are
    ignored, so nothing in the environment can redirect the call.
    """
    import boto3
    from botocore.config import Config

    # botocore logs request bodies (the prompt) at DEBUG; keep its loggers quieter.
    botocore_logger = logging.getLogger("botocore")
    botocore_logger.setLevel(max(logging.WARNING, botocore_logger.level))
    options: dict[str, Any] = {
        "connect_timeout": CONNECT_TIMEOUT_SECONDS,
        "read_timeout": READ_TIMEOUT_SECONDS,
        "retries": {"total_max_attempts": TOTAL_ATTEMPTS, "mode": "standard"},
    }
    if endpoint_url is None:
        return boto3.client("bedrock-runtime", region_name=region, config=Config(**options))
    options["ignore_configured_endpoint_urls"] = True
    return boto3.client(
        "bedrock-runtime",
        region_name=region,
        endpoint_url=endpoint_url,
        config=Config(**options),
    )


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
    if isinstance(exc, EndpointMismatchError):
        return NOT_CONFIGURED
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
        # A proxy such as the FDE gateway can answer with a bare HTTP status and no AWS
        # error type (botocore then reports an empty or numeric code): use the status.
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if status == 429:
            return THROTTLED
        if status in (401, 403):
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
        route: Route | None = None,
    ) -> None:
        self.model_id = model_id.strip()
        self.region = region.strip()
        # No route given (direct construction, Week 1 tests): the SDK default endpoint.
        self.route = route or Route(None)
        # Cost is estimated only when both prices are valid; otherwise it stays 0.0.
        self.input_usd_per_1k = _valid_price(input_usd_per_1k)
        self.output_usd_per_1k = _valid_price(output_usd_per_1k)
        self._client_factory = client_factory
        self._client: Any = None

    def complete(self, request: ModelRequest) -> ModelResult:
        if self.route.error:
            return self._fallback(self.route.error)
        if not self.model_id or not self.region:
            return self._fallback(NOT_CONFIGURED)
        try:
            if self._client is None:
                self._client = create_client(
                    self._client_factory, self.region, self.route.endpoint_url
                )
            response = self._client.converse(**self._converse_arguments(request))
            return self._parse(response)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a named fallback
            return self._fallback(self._classify(exc))

    def _classify(self, exc: BaseException) -> str:
        return classify_error(exc)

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
            # A discarded reply still used tokens; a call that failed reports none.
            estimated_cost_usd=self._cost(input_units, output_units),
            fallback_used=True,
            fallback_reason=reason,
        )


class NextRequestGateway(BedrockGateway):
    """The Week 3 gateway: stricter than the Claim Brief's, which keeps the base class.

    - Every call needs the FDE gateway route, however this object was built.
    - A tool request is detected before anything else in the reply. The base parser
      keeps only the text blocks, so one beside a valid answer would go unnoticed.
    - Only a reply that finished normally and reports valid token usage is accepted.
    - A provider error is retryable only when it is positively transient.
    """

    @property
    def endpoint_verified(self) -> bool:
        """True once a client exists: create_client returns only one pinned to the gateway."""
        return self._client is not None

    def prepare(self) -> str:
        """Create the client now. Returns the reason it cannot be created, or empty.

        Creating it can take time, so the caller does this before its last checks and before
        an attempt is charged (NR-08). Nothing is sent.
        """
        if not self._is_routed() or not self.model_id or not self.region:
            return NOT_CONFIGURED
        try:
            if self._client is None:
                self._client = create_client(
                    self._client_factory, self.region, self.route.endpoint_url
                )
        except Exception as exc:  # noqa: BLE001 - its text could hold a setting
            return self._classify(exc)
        return ""

    def _is_routed(self) -> bool:
        endpoint = self.route.endpoint_url
        return not self.route.error and endpoint is not None and is_gateway_endpoint(endpoint)

    def complete(self, request: ModelRequest) -> ModelResult:
        if not self._is_routed():
            return self._fallback(NOT_CONFIGURED)
        return super().complete(request)

    def _classify(self, exc: BaseException) -> str:
        return _classify_next_request_error(exc)

    def _parse(self, response: Any) -> ModelResult:
        if not isinstance(response, dict):
            raise TypeError("response is not an object")
        usage = response.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        units_in, units_out = (
            value if _is_token_count(value) else None
            for value in (usage.get("inputTokens"), usage.get("outputTokens"))
        )
        complete = units_in is not None and units_out is not None
        try:
            if _has_tool_request(response):
                # Only the reason and the token counts leave here: never the tool name, its
                # arguments or the accompanying text.
                reason = UNEXPECTED_TOOL_REQUEST
            else:
                reason = _incomplete_reason(response.get("stopReason"))
            if not reason and complete:
                return replace(super()._parse(response), reported_units=(units_in, units_out))
        except Exception as exc:  # noqa: BLE001 - unreadable content; its usage still counts
            reason = self._classify(exc)
        result = self._fallback(
            reason or MALFORMED_RESPONSE, input_units=units_in or 0, output_units=units_out or 0
        )
        # Half of the usage is not a cost: 0.0 means "not estimated", as without prices.
        cost = result.estimated_cost_usd if complete else 0.0
        return replace(result, estimated_cost_usd=cost, reported_units=(units_in, units_out))


def _incomplete_reason(stop_reason: Any) -> str:
    """The fallback reason for a reply that did not finish normally, or empty."""
    if not isinstance(stop_reason, str):
        return MALFORMED_RESPONSE
    if stop_reason in _COMPLETED_STOP_REASONS:
        return ""
    if stop_reason == "model_context_window_exceeded":
        return OUTPUT_TRUNCATED
    return _STOP_REASON_FALLBACKS.get(stop_reason, MALFORMED_RESPONSE)


def _classify_next_request_error(exc: BaseException) -> str:
    """``classify_error`` with permanent errors and provider timeouts kept out of retries.

    The shared function files every other provider error under ``service_error``, which
    Week 3 may retry. Here that needs a known transient code or status.
    """
    from botocore import exceptions as bce

    reason = classify_error(exc)
    if not isinstance(exc, bce.ClientError):
        return UNEXPECTED_ERROR if reason == SERVICE_ERROR else reason
    code = str(exc.response.get("Error", {}).get("Code", ""))
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    if code == "ServiceQuotaExceededException":  # an account limit, not a busy moment
        return UNEXPECTED_ERROR
    if reason != SERVICE_ERROR:
        return reason
    if code == "ModelTimeoutException" or status in (408, 504):
        return TIMEOUT
    if code in _TRANSIENT_CODES or status in _TRANSIENT_STATUSES:
        return SERVICE_ERROR
    return UNEXPECTED_ERROR


def _has_tool_request(response: Any) -> bool:
    """True when any content block is a tool block or the model stopped to use a tool."""
    # Covers "tool_use" and "malformed_tool_use".
    if "tool_use" in str(response.get("stopReason") or ""):
        return True
    blocks = response["output"]["message"]["content"]
    return any(_is_tool_block(block) for block in blocks)


def _is_tool_block(block: Any) -> bool:
    if not isinstance(block, dict):
        return False
    # The SDK reports a block type it does not know as SDK_UNKNOWN_MEMBER with its name.
    unknown = block.get("SDK_UNKNOWN_MEMBER")
    names = [*block, unknown.get("name") if isinstance(unknown, dict) else ""]
    return any("tool" in str(name).lower() for name in names)


def _units(value: Any) -> int:
    """Token count from a usage field, or 0 when it is missing or not a whole number."""
    return value if _is_token_count(value) else 0


def _is_token_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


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
            route=resolve_route(settings, require_gateway=False),
        )
    if provider not in ("", "none"):
        logger.warning("model_gateway unknown provider ignored; AI answers are off")
    return None


def build_next_request_gateway(
    settings: Settings,
    *,
    client_factory: ClientFactory = default_client_factory,
) -> NextRequestGateway | None:
    """Return the Week 3 gateway, or None when the assistant's model is not configured.

    Unlike the Claim Brief, there is no direct AWS route: without a valid FDE gateway
    URL nothing is built and no client exists. None always means ``not_configured``.
    """
    if settings.model_provider.strip().lower() != PROVIDER:
        return None
    route = resolve_route(settings, require_gateway=True)
    if route.error or not settings.bedrock_model_id.strip() or not settings.aws_region.strip():
        logger.warning("next_request_gateway not built reason=%s", NOT_CONFIGURED)
        return None
    return NextRequestGateway(
        settings.bedrock_model_id,
        settings.aws_region,
        client_factory=client_factory,
        input_usd_per_1k=settings.bedrock_input_usd_per_1k,
        output_usd_per_1k=settings.bedrock_output_usd_per_1k,
        route=route,
    )
