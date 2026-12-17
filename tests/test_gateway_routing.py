"""T2 AC1, AC2, AC11: FDE gateway routing and no accidental direct AWS calls.

Stubbed client factories only; no network and no real keys. The independent-review
scenario (a call reaching the default AWS endpoint while FDE credentials are set) is
covered by the tests marked "direct AWS".
"""

from __future__ import annotations

import logging
import os

import pytest

from app.config import Settings
from app.modernization import bedrock
from app.modernization.bedrock import (
    NOT_CONFIGURED,
    BedrockGateway,
    Route,
    build_brief_gateway,
    gateway_endpoint,
    resolve_route,
)
from app.modernization.contracts import ModelRequest
from app.modernization.embeddings import TitanEmbedder, build_embedder
from tests.policy_fakes import GATEWAY_BASE, GATEWAY_ENDPOINT, REGION, RecordingFactory

TOKEN_MARKER = "synthetic-token-marker-not-a-key"  # noqa: S105 - synthetic test marker
REQUEST = ModelRequest("claim_brief", "v1", "<facts>synthetic</facts>")
BRIEF = {"model_provider": "bedrock", "bedrock_model_id": "example.model-v1", "aws_region": REGION}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


def _always_clean(text: str) -> bool:
    return True


# AC1: the setting and the endpoint ------------------------------------------------


def test_gateway_setting_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("FDE_GATEWAY_BASE_URL", f" {GATEWAY_BASE} ")
    assert Settings.from_env().fde_gateway_base_url == GATEWAY_BASE
    assert Settings().fde_gateway_base_url == ""


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        (GATEWAY_BASE, GATEWAY_ENDPOINT),
        (GATEWAY_BASE + "/", GATEWAY_ENDPOINT),
        ("https://gateway.example.test", "https://gateway.example.test/bedrock"),
        ("https://gateway.example.test:8443/x", "https://gateway.example.test:8443/x/bedrock"),
        ("http://gateway.example.test", None),
        ("ftp://gateway.example.test", None),
        ("https://", None),
        ("gateway.example.test", None),
        ("https://user:pass@gateway.example.test", None),
        ("https://gateway.example.test/?next=x", None),
        ("https://gateway.example.test/#frag", None),
        ("https://gateway.example.test:notaport", None),
    ],
)
def test_gateway_endpoint_accepts_only_https(base, expected):
    assert gateway_endpoint(base) == expected


def test_brief_client_uses_the_gateway_endpoint_when_configured():
    factory = RecordingFactory()
    settings = Settings(**BRIEF, fde_gateway_base_url=GATEWAY_BASE)
    gateway = build_brief_gateway(settings, client_factory=factory)
    result = gateway.complete(REQUEST)
    assert not result.fallback_used
    assert factory.calls == [(REGION, GATEWAY_ENDPOINT)]


def test_brief_without_gateway_or_token_is_created_exactly_as_in_week_1():
    calls = []

    def week1_factory(region):  # the Week 1 one-argument factory shape
        calls.append(region)
        return RecordingFactory()(region)

    gateway = build_brief_gateway(Settings(**BRIEF), client_factory=week1_factory)
    assert gateway.route == Route(None)
    assert not gateway.complete(REQUEST).fallback_used
    assert calls == [REGION]


def test_embedding_client_uses_the_gateway_endpoint():
    factory = RecordingFactory()
    settings = Settings(aws_region=REGION, fde_gateway_base_url=GATEWAY_BASE)
    embedder = build_embedder(settings, outbound_check=_always_clean, client_factory=factory)
    assert not embedder.embed("windstorm or hail").fallback_used
    assert factory.calls == [(REGION, GATEWAY_ENDPOINT)]


# AC2: no accidental direct AWS calls ----------------------------------------------


def test_direct_aws_token_without_gateway_blocks_the_brief(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    factory = RecordingFactory()
    gateway = build_brief_gateway(Settings(**BRIEF), client_factory=factory)
    result = gateway.complete(REQUEST)
    assert result.fallback_used and result.fallback_reason == NOT_CONFIGURED
    assert factory.calls == []


def test_direct_aws_token_without_gateway_blocks_embeddings(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    factory = RecordingFactory()
    embedder = build_embedder(
        Settings(aws_region=REGION), outbound_check=_always_clean, client_factory=factory
    )
    result = embedder.embed("windstorm")
    assert result.fallback_reason == NOT_CONFIGURED
    assert factory.calls == []


def test_direct_aws_embeddings_need_the_gateway_even_without_a_token():
    # An ambient AWS credential chain must not let Week 2 calls reach AWS directly.
    factory = RecordingFactory()
    embedder = build_embedder(
        Settings(aws_region=REGION), outbound_check=_always_clean, client_factory=factory
    )
    assert embedder.embed("windstorm").fallback_reason == NOT_CONFIGURED
    assert factory.calls == []


def test_direct_aws_default_factory_is_never_reached_with_the_token(monkeypatch):
    import boto3

    def fail(*args, **kwargs):
        raise AssertionError("an AWS client was created")

    monkeypatch.setattr(boto3, "client", fail)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    brief = build_brief_gateway(Settings(**BRIEF))
    embedder = build_embedder(Settings(aws_region=REGION), outbound_check=_always_clean)
    assert brief.complete(REQUEST).fallback_reason == NOT_CONFIGURED
    assert embedder.embed("windstorm").fallback_reason == NOT_CONFIGURED


@pytest.mark.parametrize("base", ["http://gateway.example.test", "not a url"])
def test_non_https_gateway_is_rejected_before_any_client(base):
    factory = RecordingFactory()
    settings = Settings(**BRIEF, fde_gateway_base_url=base)
    assert resolve_route(settings, require_gateway=False).error == NOT_CONFIGURED
    assert build_brief_gateway(settings, client_factory=factory).complete(REQUEST).fallback_used
    embedder = build_embedder(settings, outbound_check=_always_clean, client_factory=factory)
    assert embedder.embed("windstorm").fallback_reason == NOT_CONFIGURED
    assert factory.calls == []


def test_direct_aws_resolved_endpoint_is_checked_before_the_first_call():
    factory = RecordingFactory(endpoint_override="https://bedrock-runtime.us-east-1.amazonaws.com")
    settings = Settings(**BRIEF, fde_gateway_base_url=GATEWAY_BASE)
    brief = build_brief_gateway(settings, client_factory=factory)
    embedder = build_embedder(settings, outbound_check=_always_clean, client_factory=factory)
    assert brief.complete(REQUEST).fallback_reason == NOT_CONFIGURED
    assert embedder.embed("windstorm").fallback_reason == NOT_CONFIGURED
    assert factory.invocations == []
    assert all(client.conversations == [] for client in factory.clients)


@pytest.mark.parametrize("variable", ["AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_BEDROCK_RUNTIME"])
def test_direct_aws_endpoint_variables_cannot_redirect_the_gateway(monkeypatch, variable):
    monkeypatch.setenv(variable, "https://elsewhere.example.test")
    client = bedrock.default_client_factory(REGION, endpoint_url=GATEWAY_ENDPOINT)
    assert client.meta.endpoint_url == GATEWAY_ENDPOINT
    checked = bedrock.create_client(bedrock.default_client_factory, REGION, GATEWAY_ENDPOINT)
    assert checked.meta.endpoint_url == GATEWAY_ENDPOINT


def test_token_value_is_never_read_into_settings_or_logged(monkeypatch, caplog):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    monkeypatch.setenv("FDE_GATEWAY_BASE_URL", "http://insecure.example.test")
    settings = Settings.from_env()
    assert TOKEN_MARKER not in repr(settings)
    with caplog.at_level(logging.DEBUG):
        build_brief_gateway(Settings(**BRIEF)).complete(REQUEST)
        build_embedder(settings, outbound_check=_always_clean).embed("windstorm")
    assert TOKEN_MARKER not in caplog.text
    assert bedrock.bearer_token_present()
    assert not bedrock.bearer_token_present({"AWS_BEARER_TOKEN_BEDROCK": "  "})


def test_directly_constructed_gateways_keep_the_week_1_default_route():
    assert BedrockGateway("m", REGION).route == Route(None)
    embedder = TitanEmbedder(REGION, route=Route(None), outbound_check=_always_clean)
    # Without a gateway endpoint the embedder never builds a client.
    assert embedder.embed("windstorm").fallback_reason == NOT_CONFIGURED


# F02 regression: no default-endpoint client while the key is set; no AWS host as gateway


def test_directly_constructed_brief_gateway_cannot_reach_aws_with_the_token(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    factory = RecordingFactory()
    gateway = BedrockGateway("example.model-v1", REGION, client_factory=factory)
    result = gateway.complete(REQUEST)
    assert result.fallback_used and result.fallback_reason == NOT_CONFIGURED
    assert factory.calls == []


def test_create_client_refuses_the_default_endpoint_with_the_token(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", TOKEN_MARKER)
    factory = RecordingFactory()
    with pytest.raises(bedrock.EndpointMismatchError):
        bedrock.create_client(factory, REGION, None)
    assert factory.calls == []
    # With the gateway endpoint the same key is allowed through.
    assert bedrock.create_client(factory, REGION, GATEWAY_ENDPOINT).meta.endpoint_url


@pytest.mark.parametrize(
    "base",
    [
        "https://bedrock-runtime.us-east-1.amazonaws.com",
        "https://BEDROCK-RUNTIME.us-east-1.AMAZONAWS.COM/",
        "https://bedrock-runtime.us-east-1.amazonaws.com./x",
        "https://bedrock-runtime.cn-north-1.amazonaws.com.cn",
        "https://bedrock-runtime.us-east-1.api.aws",
        "https://amazonaws.com",
    ],
)
def test_an_aws_service_host_is_not_accepted_as_the_gateway(base):
    assert gateway_endpoint(base) is None
    settings = Settings(**BRIEF, fde_gateway_base_url=base)
    assert resolve_route(settings, require_gateway=True).error == NOT_CONFIGURED


def test_a_gateway_host_that_only_mentions_aws_is_accepted():
    assert gateway_endpoint("https://amazonaws.com.gateway.example.test") is not None
