"""NR-02: one structured model call through the gateway. Scripted client; no network."""

from __future__ import annotations

import logging
import socket
from dataclasses import replace

import pytest
from botocore import exceptions as bce

from app.config import Settings
from app.modernization import bedrock
from app.modernization.bedrock import (
    RETRYABLE_REASONS,
    UNEXPECTED_TOOL_REQUEST,
    BedrockGateway,
    NextRequestGateway,
    Route,
    build_brief_gateway,
    build_next_request_gateway,
)
from app.modernization.contracts import ModelRequest
from tests.next_request_fakes import (
    GATEWAY_ENDPOINT,
    SETTINGS,
    ScriptedClient,
    answer,
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)

REQUEST = ModelRequest(
    feature="next_request",
    prompt_version="v1",
    input_text='{"item_id": "sample_item"}',
    max_output_units=200,
    instructions="Answer with IDs only.",
)
VALID = text_block(answer("sample_item"))
SECRET = "synthetic-argument-marker"  # noqa: S105 - synthetic test marker
TOOL = tool_block("update_claim_status", target=SECRET)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    isolate_network(monkeypatch, tmp_path)


def test_the_network_guard_blocks_every_way_out():
    with socket.socket() as sock:
        for attempt in (
            lambda: sock.connect(("192.0.2.1", 443)),
            lambda: sock.connect_ex(("192.0.2.1", 443)),
            lambda: socket.create_connection(("192.0.2.1", 443)),
            lambda: socket.getaddrinfo("gateway.example.test", 443),
        ):
            with pytest.raises(AssertionError, match="network access"):
                attempt()


def _forbidden_factory(*args, **kwargs):
    raise AssertionError("an AWS client was created")


def _client_error(code="", status=None):
    response = {"Error": {"Code": code, "Message": SECRET}}
    if status is not None:
        response["ResponseMetadata"] = {"HTTPStatusCode": status}
    return bce.ClientError(response, "Converse")


# Criterion 1: gateway only -----------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"fde_gateway_base_url": ""},
        {"fde_gateway_base_url": "http://gateway.example.test"},
        {"fde_gateway_base_url": "https://bedrock-runtime.us-east-1.amazonaws.com"},
        {"bedrock_model_id": " "},
        {"aws_region": ""},
    ],
)
def test_nothing_is_built_without_a_complete_gateway_configuration(change, caplog):
    settings = replace(SETTINGS, **change)
    assert build_next_request_gateway(settings, client_factory=_forbidden_factory) is None
    assert f"reason={bedrock.NOT_CONFIGURED}" in caplog.text


def test_nothing_is_built_by_default(caplog):
    assert build_next_request_gateway(Settings(), client_factory=_forbidden_factory) is None
    assert caplog.text == ""


def test_the_client_is_pinned_to_the_gateway():
    calls = []

    def factory(region, endpoint_url=None):
        calls.append((region, endpoint_url))
        return ScriptedClient((reply(VALID),))

    gateway = build_next_request_gateway(SETTINGS, client_factory=factory)
    assert not gateway.complete(REQUEST).fallback_used
    assert calls == [(SETTINGS.aws_region, GATEWAY_ENDPOINT)]


@pytest.mark.parametrize(
    "route",
    [
        None,
        Route(None),
        Route(None, bedrock.NOT_CONFIGURED),
        Route(""),
        Route("https://bedrock-runtime.us-east-1.amazonaws.com"),
        Route("https://bedrock-runtime.us-east-1.amazonaws.com/bedrock"),
        Route("http://gateway.example.test/bedrock"),
        Route("https://gateway.example.test/other"),
    ],
)
def test_direct_construction_cannot_bypass_the_gateway(route):
    options = {} if route is None else {"route": route}
    gateway = NextRequestGateway(
        "example.model-v1", "us-east-1", client_factory=_forbidden_factory, **options
    )
    result = gateway.complete(REQUEST)
    assert result.fallback_reason == bedrock.NOT_CONFIGURED
    assert not gateway.endpoint_verified


def test_a_route_lost_after_the_first_call_stops_the_next_one():
    gateway, client = scripted_gateway(reply(VALID), reply(VALID))
    assert not gateway.complete(REQUEST).fallback_used
    gateway.route = Route(None)
    assert gateway.complete(REQUEST).fallback_reason == bedrock.NOT_CONFIGURED
    assert len(client.calls) == 1


def test_a_client_for_another_endpoint_is_never_called():
    client = ScriptedClient((reply(VALID),))
    client.meta.endpoint_url = "https://elsewhere.example.test/bedrock"
    gateway = build_next_request_gateway(SETTINGS, client_factory=lambda *a, **k: client)
    assert gateway.complete(REQUEST).fallback_reason == bedrock.NOT_CONFIGURED
    assert client.calls == [] and not gateway.endpoint_verified


def test_the_claim_brief_route_is_unchanged():
    without_gateway = replace(SETTINGS, fde_gateway_base_url="")
    gateway = build_brief_gateway(without_gateway, client_factory=_forbidden_factory)
    assert type(gateway) is BedrockGateway
    assert gateway.route.endpoint_url is None and gateway.route.error == ""


# Criterion 2: no tools offered -------------------------------------------------------


def test_the_request_offers_no_tools():
    gateway, client = scripted_gateway(reply(VALID))
    result = gateway.complete(REQUEST)
    assert gateway.endpoint_verified
    assert result.output_text == VALID["text"]
    assert result.estimated_cost_usd == pytest.approx(300 * 0.00006 / 1000 + 20 * 0.00024 / 1000)
    (sent,) = client.calls
    assert set(sent) == {"modelId", "messages", "inferenceConfig", "system"}
    assert sent["inferenceConfig"]["maxTokens"] == 200


# Criterion 3: named reasons and the retryable set ------------------------------------


@pytest.mark.parametrize(
    ("scripted", "reason", "retryable"),
    [
        (_client_error("ThrottlingException"), "throttled", True),
        (_client_error(status=429), "throttled", True),
        (_client_error("InternalServerException"), "service_error", True),
        (_client_error(status=503), "service_error", True),
        (_client_error("InternalServerException", 500), "service_error", True),
        (_client_error("ServiceUnavailableException", 503), "service_error", True),
        (_client_error("ModelNotReadyException"), "service_error", True),
        (_client_error("ModelNotReadyException", 429), "throttled", True),
        (_client_error(status=500), "service_error", True),
        (_client_error(status=502), "service_error", True),
        (bce.EndpointConnectionError(endpoint_url="x"), "connection_failure", True),
        # B4: permanent provider errors and provider timeouts are never retryable.
        (_client_error("ValidationException", 400), "unexpected_error", False),
        (_client_error("ValidationException"), "unexpected_error", False),
        (_client_error("ResourceNotFoundException", 404), "unexpected_error", False),
        (_client_error("ModelErrorException", 424), "unexpected_error", False),
        (_client_error("ServiceQuotaExceededException", 400), "unexpected_error", False),
        (_client_error("SomethingNewException"), "unexpected_error", False),
        (_client_error(status=400), "unexpected_error", False),
        (_client_error(status=404), "unexpected_error", False),
        (_client_error(status=501), "unexpected_error", False),
        (bce.ParamValidationError(report=SECRET), "unexpected_error", False),
        (_client_error("ModelTimeoutException", 408), "timeout", False),
        (_client_error("ModelTimeoutException"), "timeout", False),
        (_client_error(status=408), "timeout", False),
        (_client_error(status=504), "timeout", False),
        (bce.ReadTimeoutError(endpoint_url="x"), "timeout", False),
        (bce.ConnectTimeoutError(endpoint_url="x"), "timeout", False),
        (_client_error("AccessDeniedException"), "access_denied", False),
        (bce.NoCredentialsError(), "missing_credentials", False),
        (bce.NoRegionError(), "not_configured", False),
        (RuntimeError(SECRET), "unexpected_error", False),
        (reply(), "malformed_response", False),
        ({"stopReason": "end_turn"}, "malformed_response", False),
        (None, "malformed_response", False),
        ("not an object", "malformed_response", False),
        (reply(VALID, stop_reason="max_tokens"), "output_truncated", False),
        (reply(VALID, stop_reason="content_filtered"), "content_filtered", False),
        (reply(VALID, stop_reason="guardrail_intervened"), "content_filtered", False),
        (reply(TOOL), "unexpected_tool_request", False),
    ],
)
def test_each_failure_has_its_reason_and_only_transient_ones_are_retryable(
    scripted, reason, retryable, caplog
):
    gateway, client = scripted_gateway(scripted)
    result = gateway.complete(REQUEST)
    assert result.fallback_used and result.output_text == ""
    assert result.fallback_reason == reason
    assert (reason in RETRYABLE_REASONS) is retryable
    assert len(client.calls) == 1  # the gateway itself never retries
    assert SECRET not in caplog.text


def test_exactly_three_reasons_are_retryable():
    assert {"throttled", "service_error", "connection_failure"} == RETRYABLE_REASONS


def test_the_shared_classification_is_unchanged_for_the_claim_brief():
    for error in (
        _client_error("ValidationException", 400),
        _client_error("ResourceNotFoundException", 404),
        _client_error("ModelTimeoutException", 408),
        bce.ParamValidationError(report="x"),
    ):
        assert bedrock.classify_error(error) == "service_error"


# B3: only a reply that finished normally, with valid usage, is accepted --------------


@pytest.mark.parametrize("stop_reason", ["end_turn", "stop_sequence"])
def test_a_finished_reply_is_accepted(stop_reason):
    gateway, client = scripted_gateway(reply(VALID, stop_reason=stop_reason))
    result = gateway.complete(REQUEST)
    assert not result.fallback_used and result.output_text == VALID["text"]
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    ("stop_reason", "reason"),
    [
        ("malformed_model_output", "malformed_response"),
        ("model_context_window_exceeded", "output_truncated"),
        ("something_new", "malformed_response"),
        ("END_TURN", "malformed_response"),
        ("", "malformed_response"),
        (None, "malformed_response"),
        (["end_turn"], "malformed_response"),
    ],
)
def test_an_unsuccessful_or_unknown_stop_reason_discards_a_valid_answer(stop_reason, reason):
    gateway, client = scripted_gateway(reply(VALID, stop_reason=stop_reason))
    result = gateway.complete(REQUEST)
    assert result.fallback_reason == reason and result.output_text == ""
    assert reason not in RETRYABLE_REASONS
    assert (result.input_units, result.output_units) == (300, 20)
    assert len(client.calls) == 1


def test_a_missing_stop_reason_discards_a_valid_answer():
    raw = reply(VALID)
    del raw["stopReason"]
    gateway, client = scripted_gateway(raw)
    assert gateway.complete(REQUEST).fallback_reason == "malformed_response"
    assert len(client.calls) == 1


@pytest.mark.parametrize("field", ["inputTokens", "outputTokens"])
@pytest.mark.parametrize("value", [True, False, 1.0, 1.5, "20", -1, None, [1]])
def test_invalid_token_usage_discards_a_valid_answer(field, value):
    raw = reply(VALID)
    raw["usage"][field] = value
    gateway, client = scripted_gateway(raw)
    result = gateway.complete(REQUEST)
    assert result.fallback_reason == "malformed_response" and result.output_text == ""
    assert 0 in (result.input_units, result.output_units)
    assert len(client.calls) == 1


@pytest.mark.parametrize("usage", [None, {}, [], "300"])
def test_missing_token_usage_discards_a_valid_answer(usage):
    gateway, _ = scripted_gateway({**reply(VALID), "usage": usage})
    assert gateway.complete(REQUEST).fallback_reason == "malformed_response"


# Criterion 4: tool requests are detected before text is extracted ---------------------


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(reply(TOOL), id="alone"),
        pytest.param(reply(TOOL, VALID), id="before a valid answer"),
        pytest.param(reply(VALID, TOOL), id="after a valid answer"),
        pytest.param(reply(VALID, tool_block("get_claim_snapshot")), id="a real tool name"),
        pytest.param(reply(VALID, TOOL, stop_reason="max_tokens"), id="with max_tokens"),
        pytest.param(reply(TOOL, stop_reason="content_filtered"), id="with content_filtered"),
        pytest.param(reply(VALID, stop_reason="tool_use"), id="stop reason only"),
        pytest.param(reply(VALID, stop_reason="malformed_tool_use"), id="malformed tool use"),
        pytest.param(reply(TOOL, VALID, stop_reason="something_new"), id="unknown stop reason"),
        pytest.param(reply(TOOL, VALID, stop_reason=None), id="no stop reason"),
        pytest.param({"stopReason": "tool_use"}, id="stop reason without output"),
        pytest.param(reply(VALID, {"toolResult": {"content": []}}), id="tool result block"),
        pytest.param(
            reply(VALID, {"SDK_UNKNOWN_MEMBER": {"name": "serverToolUse"}}),
            id="tool type the SDK does not know",
        ),
    ],
)
def test_a_tool_request_discards_the_whole_reply(raw, caplog):
    caplog.set_level(logging.DEBUG)
    gateway, client = scripted_gateway(raw)
    result = gateway.complete(REQUEST)
    assert len(client.calls) == 1
    assert result.fallback_used
    assert result.fallback_reason == UNEXPECTED_TOOL_REQUEST
    assert result.output_text == ""
    expected = (300, 20) if "usage" in raw else (0, 0)
    assert (result.input_units, result.output_units) == expected
    for private in (SECRET, "update_claim_status", "get_claim_snapshot", "sample_item"):
        assert private not in repr(result)
        assert private not in caplog.text


@pytest.mark.parametrize(
    "block",
    [
        {"reasoningContent": {"reasoningText": {"text": "a tool is not needed"}}},
        {"SDK_UNKNOWN_MEMBER": {"name": "somethingNew"}},
    ],
)
def test_other_blocks_and_the_word_tool_in_text_are_not_tool_requests(block):
    gateway, _ = scripted_gateway(reply(block, text_block("no tool needed")))
    result = gateway.complete(REQUEST)
    assert not result.fallback_used
    assert result.output_text == "no tool needed"


@pytest.mark.parametrize("usage", [None, {}, {"inputTokens": "x", "outputTokens": -1}])
def test_a_tool_request_with_odd_usage_is_still_a_security_stop(usage):
    gateway, _ = scripted_gateway({**reply(VALID, TOOL), "usage": usage})
    result = gateway.complete(REQUEST)
    assert result.fallback_reason == UNEXPECTED_TOOL_REQUEST
    assert (result.input_units, result.output_units) == (0, 0)


# Criterion 7: the Claim Brief still parses as before ----------------------------------


def test_the_claim_brief_parser_is_unchanged():
    assert issubclass(NextRequestGateway, BedrockGateway)
    client = ScriptedClient((reply(VALID, TOOL),))
    gateway = build_brief_gateway(SETTINGS, client_factory=lambda region, endpoint_url: client)
    result = gateway.complete(REQUEST)
    assert not result.fallback_used
    assert result.output_text == VALID["text"]
    assert len(client.calls) == 1


def test_an_unplanned_call_shows_up_in_the_call_count():
    gateway, client = scripted_gateway(reply(VALID))
    gateway.complete(REQUEST)
    assert len(client.calls) == 1
    # The gateway hides the fake's error behind a fallback; the count does not lie.
    assert gateway.complete(REQUEST).fallback_reason == "unexpected_error"
    assert len(client.calls) == 2
