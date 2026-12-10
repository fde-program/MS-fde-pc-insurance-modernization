"""JV-04: Bedrock gateway with safe fallback. Stubbed clients only; no network, no keys."""

from __future__ import annotations

import logging
import os
import socket
from pathlib import Path

import pytest
from botocore import exceptions as bce
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.modernization import bedrock
from app.modernization.bedrock import BedrockGateway, build_brief_gateway
from app.modernization.claim_brief_model import generate_answers
from app.modernization.contracts import ModelRequest

MODEL_ID = "example.synthetic-model-v1"
REGION = "us-east-1"
REQUEST = ModelRequest(
    feature="claim_brief",
    prompt_version="claim-brief-v1",
    input_text="<claim_facts>synthetic</claim_facts>",
    max_output_units=900,
    instructions="Answer only from the facts.",
)
LEAKY_MESSAGE = "account 123456789012 user synthetic-secret-marker"


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    for key in [key for key in os.environ if key.startswith("AWS_")]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))

    real_connect = socket.socket.connect
    loopback = {"127.0.0.1", "::1", "localhost"}

    def loopback_only(sock, address, *args, **kwargs):
        # The test client's event loop uses a loopback socket pair on Windows.
        if isinstance(address, tuple) and address[0] in loopback:
            return real_connect(sock, address, *args, **kwargs)
        raise AssertionError("network access attempted in a test")

    def no_connection(*args, **kwargs):
        raise AssertionError("network access attempted in a test")

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connection)
    monkeypatch.setattr(socket, "create_connection", no_connection)


def _forbidden_factory(region):
    raise AssertionError("an AWS client was created")


class StubClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = []

    def converse(self, **arguments):
        self.calls.append(arguments)
        if self.error is not None:
            raise self.error
        return self.response


def _gateway(client):
    return BedrockGateway(MODEL_ID, REGION, client_factory=lambda region: client)


def _ok_response(text='{"answers": []}'):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "usage": {"inputTokens": 812, "outputTokens": 143, "totalTokens": 955},
        "stopReason": "end_turn",
    }


def _client_error(code):
    return bce.ClientError({"Error": {"Code": code, "Message": LEAKY_MESSAGE}}, "Converse")


# Criterion 2: provider "none" by default; no client is ever created.


def test_default_settings_select_no_provider():
    settings = Settings()
    assert settings.model_provider == "none"
    assert build_brief_gateway(settings, client_factory=_forbidden_factory) is None


def test_settings_read_non_secret_values_from_the_environment(monkeypatch):
    monkeypatch.setenv("LOSS_DESK_MODEL_PROVIDER", "bedrock")
    monkeypatch.setenv("LOSS_DESK_BEDROCK_MODEL_ID", MODEL_ID)
    monkeypatch.setenv("AWS_REGION", REGION)
    settings = Settings.from_env()
    assert (settings.model_provider, settings.bedrock_model_id, settings.aws_region) == (
        "bedrock",
        MODEL_ID,
        REGION,
    )
    field_names = set(Settings.__dataclass_fields__)
    assert not any("key" in name and "bridge" not in name for name in field_names)
    assert not any("token" in name or "credential" in name for name in field_names)


def test_app_with_provider_none_never_creates_an_aws_client(tmp_path, monkeypatch):
    import boto3
    import boto3.session

    def fail(*args, **kwargs):
        raise AssertionError("boto3 client created with provider none")

    monkeypatch.setattr(boto3, "client", fail)
    monkeypatch.setattr(boto3.session.Session, "client", fail)
    app = create_app(Settings(database_path=tmp_path / "app.db", seed_on_start=True))
    assert app.state.brief_gateway is None
    with TestClient(app) as client:
        client.post("/session", data={"actor_id": "eli.brooks"}, follow_redirects=False)
        page = client.get("/claims/JVM-CL-260014")
    assert page.status_code == 200
    assert "AI summary unavailable" in page.text


def test_unknown_provider_is_ignored():
    settings = Settings(model_provider="someone-else")
    assert build_brief_gateway(settings, client_factory=_forbidden_factory) is None


def test_bedrock_provider_builds_a_lazy_gateway():
    settings = Settings(model_provider="Bedrock", bedrock_model_id=MODEL_ID, aws_region=REGION)
    gateway = build_brief_gateway(settings, client_factory=_forbidden_factory)
    assert isinstance(gateway, BedrockGateway)
    assert (gateway.model_id, gateway.region) == (MODEL_ID, REGION)


@pytest.mark.parametrize(("model_id", "region"), [("", REGION), (MODEL_ID, "")])
def test_missing_model_or_region_falls_back_without_a_client(model_id, region):
    gateway = BedrockGateway(model_id, region, client_factory=_forbidden_factory)
    result = gateway.complete(REQUEST)
    assert result.fallback_used
    assert result.fallback_reason == "not_configured"


# Criterion 3: timeouts, one attempt, named fallback reasons, nothing raises.


def test_client_uses_short_timeouts_and_a_single_attempt(monkeypatch):
    # botocore resolves credentials when a client is built; keep that lookup offline.
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    client = bedrock.default_client_factory(REGION)
    config = client.meta.config
    assert config.connect_timeout <= 5
    assert config.read_timeout <= 20
    assert config.retries["total_max_attempts"] == 1
    assert client.meta.region_name == REGION
    assert client.meta.service_model.service_name == "bedrock-runtime"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (bce.NoCredentialsError(), "missing_credentials"),
        (bce.PartialCredentialsError(provider="env", cred_var="x"), "missing_credentials"),
        (bce.EndpointConnectionError(endpoint_url="https://bedrock.invalid"), "connection_failure"),
        (bce.ConnectionClosedError(endpoint_url="https://bedrock.invalid"), "connection_failure"),
        (bce.ConnectTimeoutError(endpoint_url="https://bedrock.invalid"), "timeout"),
        (bce.ReadTimeoutError(endpoint_url="https://bedrock.invalid"), "timeout"),
        (_client_error("ThrottlingException"), "throttled"),
        (_client_error("ServiceQuotaExceededException"), "throttled"),
        (_client_error("AccessDeniedException"), "access_denied"),
        (_client_error("UnrecognizedClientException"), "access_denied"),
        (_client_error("ExpiredTokenException"), "access_denied"),
        (_client_error("ValidationException"), "service_error"),
        (_client_error("ModelNotReadyException"), "service_error"),
        (RuntimeError("anything else"), "unexpected_error"),
    ],
)
def test_each_failure_maps_to_a_named_fallback(error, reason):
    result = _gateway(StubClient(error=error)).complete(REQUEST)
    assert result.fallback_used
    assert result.fallback_reason == reason
    assert result.output_text == ""
    assert (result.provider, result.model) == ("bedrock", MODEL_ID)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (bce.NoRegionError(), "not_configured"),
        (bce.InvalidRegionError(region_name="not a region"), "not_configured"),
        (bce.NoCredentialsError(), "missing_credentials"),
        (bce.NoAuthTokenError(), "missing_credentials"),
        (bce.CredentialRetrievalError(provider="env", error_msg="x"), "missing_credentials"),
        (bce.ProfileNotFound(profile="missing"), "missing_credentials"),
        (bce.ProxyConnectionError(proxy_url="http://proxy.invalid"), "connection_failure"),
        (bce.SSLError(endpoint_url="https://x", error="x"), "connection_failure"),
        (bce.ParamValidationError(report="x"), "service_error"),
        (RuntimeError("factory broke"), "unexpected_error"),
    ],
)
def test_client_creation_failure_falls_back(error, reason):
    def factory(region):
        raise error

    result = BedrockGateway(MODEL_ID, REGION, client_factory=factory).complete(REQUEST)
    assert result.fallback_used
    assert result.fallback_reason == reason


def test_model_id_and_region_are_trimmed():
    gateway = BedrockGateway(f" {MODEL_ID}\n", f" {REGION} ", client_factory=_forbidden_factory)
    assert (gateway.model_id, gateway.region) == (MODEL_ID, REGION)


def test_client_factory_keeps_botocore_debug_logging_off(monkeypatch):
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    botocore_logger = logging.getLogger("botocore")
    monkeypatch.setattr(botocore_logger, "level", logging.DEBUG)
    bedrock.default_client_factory(REGION)
    assert botocore_logger.level >= logging.WARNING


@pytest.mark.parametrize(
    "response",
    [
        {},
        None,
        "not a dict",
        {"output": {"message": {"content": []}}, "usage": {"inputTokens": 1, "outputTokens": 1}},
        {"output": {"message": {"content": [{"image": {}}]}}, "usage": {}},
        {"output": {"message": {"content": [{"text": 42}]}}, "usage": {}},
        {"output": {"message": {"content": [{"text": "ok"}]}}},
        {"output": {"message": {"content": [{"text": "ok"}]}}, "usage": {"inputTokens": "x"}},
    ],
)
def test_malformed_responses_fall_back(response):
    result = _gateway(StubClient(response=response)).complete(REQUEST)
    assert result.fallback_used
    assert result.fallback_reason == "malformed_response"


def test_fallback_log_names_the_reason_but_not_the_error_text(caplog):
    caplog.set_level(logging.DEBUG)
    _gateway(StubClient(error=_client_error("AccessDeniedException"))).complete(REQUEST)
    text = caplog.text
    assert "reason=access_denied" in text
    assert "123456789012" not in text
    assert "synthetic-secret-marker" not in text
    assert REQUEST.input_text not in text


# Criterion 4: a successful call reports provider, model and token counts.


def test_success_reports_usage_and_sends_instructions_separately():
    client = StubClient(response=_ok_response('{"answers": ["x"]}'))
    result = _gateway(client).complete(REQUEST)
    assert result.fallback_used is False
    assert result.fallback_reason == ""
    assert (result.provider, result.model) == ("bedrock", MODEL_ID)
    assert (result.input_units, result.output_units) == (812, 143)
    assert result.output_text == '{"answers": ["x"]}'

    (call,) = client.calls
    assert call["modelId"] == MODEL_ID
    assert call["system"] == [{"text": REQUEST.instructions}]
    assert call["messages"] == [{"role": "user", "content": [{"text": REQUEST.input_text}]}]
    assert call["inferenceConfig"]["maxTokens"] == 900
    assert REQUEST.instructions not in str(call["messages"])


def test_request_without_instructions_sends_no_system_block():
    client = StubClient(response=_ok_response())
    _gateway(client).complete(ModelRequest("f", "v1", "text"))
    assert "system" not in client.calls[0]


def test_client_is_created_once_and_reused():
    created = []
    client = StubClient(response=_ok_response())

    def factory(region):
        created.append(region)
        return client

    gateway = BedrockGateway(MODEL_ID, REGION, client_factory=factory)
    gateway.complete(REQUEST)
    gateway.complete(REQUEST)
    assert created == [REGION]
    assert len(client.calls) == 2


# End to end with the JV-03 boundary: a provider failure becomes the page fallback.


def test_claim_brief_receives_the_named_fallback_reason(app):
    claim = app.state.repositories.get_claim("JVM-CL-260014")
    gateway = _gateway(StubClient(error=bce.ReadTimeoutError(endpoint_url="https://x")))
    outcome = generate_answers(claim, gateway)
    assert outcome.state == "fallback"
    assert outcome.reason == "timeout"


# Criteria 5 and 6: example environment file and dependency.


def test_env_example_lists_names_without_values():
    root = Path(__file__).resolve().parent.parent
    lines = [
        line.strip()
        for line in (root / ".env.example").read_text(encoding="ascii").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    names = {line.split("=", 1)[0] for line in lines}
    assert {"LOSS_DESK_MODEL_PROVIDER", "LOSS_DESK_BEDROCK_MODEL_ID", "AWS_REGION"} <= names
    assert "AWS_BEARER_TOKEN_BEDROCK" in names
    for line in lines:
        name, _, value = line.partition("=")
        if name != "LOSS_DESK_MODEL_PROVIDER":
            assert value == "", f"{name} must have no value in .env.example"


def test_boto3_is_a_declared_dependency():
    root = Path(__file__).resolve().parent.parent
    assert '"boto3' in (root / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "boto3"' in (root / "uv.lock").read_text(encoding="utf-8")
