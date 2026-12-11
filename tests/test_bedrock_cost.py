"""Trainer review: the Bedrock gateway estimates cost from configured token prices.

Prices are optional settings. Without both, cost stays 0.0 ("not estimated") and
nothing else changes. Stubbed clients only; no network, no keys.
"""

from __future__ import annotations

import math
import os
import socket

import pytest

from app.config import Settings
from app.modernization import bedrock
from app.modernization.bedrock import BedrockGateway, build_brief_gateway
from tests.test_bedrock_gateway import MODEL_ID, REGION, REQUEST, StubClient, _ok_response

# Verified on-demand prices for Amazon Nova Lite, us-east-1 (see docs/operations.md).
INPUT_PRICE = 0.00006
OUTPUT_PRICE = 0.00024
# _ok_response() reports 812 input and 143 output tokens.
EXPECTED = 812 / 1000 * INPUT_PRICE + 143 / 1000 * OUTPUT_PRICE


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for key in [key for key in os.environ if key.startswith(("AWS_", "LOSS_DESK_"))]:
        monkeypatch.delenv(key, raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("network access attempted in a test")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)


def _gateway(response, input_price=INPUT_PRICE, output_price=OUTPUT_PRICE):
    return BedrockGateway(
        MODEL_ID,
        REGION,
        client_factory=lambda region: StubClient(response=response),
        input_usd_per_1k=input_price,
        output_usd_per_1k=output_price,
    )


def test_cost_is_tokens_times_the_configured_prices():
    result = _gateway(_ok_response()).complete(REQUEST)
    assert result.fallback_used is False
    assert result.estimated_cost_usd == pytest.approx(EXPECTED)
    assert result.estimated_cost_usd == pytest.approx(0.00008304)


@pytest.mark.parametrize(
    ("input_price", "output_price"),
    [
        (None, None),
        (INPUT_PRICE, None),
        (None, OUTPUT_PRICE),
        (-0.1, OUTPUT_PRICE),
        (INPUT_PRICE, math.nan),
        (INPUT_PRICE, math.inf),
        (True, OUTPUT_PRICE),
        ("0.00006", OUTPUT_PRICE),
    ],
)
def test_without_two_valid_prices_cost_is_not_estimated(input_price, output_price):
    result = _gateway(_ok_response(), input_price, output_price).complete(REQUEST)
    assert result.fallback_used is False
    assert result.estimated_cost_usd == 0.0
    assert (result.input_units, result.output_units) == (812, 143)


def test_zero_prices_are_valid():
    result = _gateway(_ok_response(), 0, 0).complete(REQUEST)
    assert result.estimated_cost_usd == 0.0


def test_a_truncated_reply_is_still_costed():
    response = _ok_response('{"answers": [')
    response["stopReason"] = "max_tokens"
    result = _gateway(response).complete(REQUEST)
    assert result.fallback_reason == bedrock.OUTPUT_TRUNCATED
    assert result.estimated_cost_usd == pytest.approx(EXPECTED)


def test_other_fallbacks_cost_nothing():
    gateway = BedrockGateway(
        MODEL_ID,
        REGION,
        client_factory=lambda region: StubClient(error=RuntimeError("boom")),
        input_usd_per_1k=INPUT_PRICE,
        output_usd_per_1k=OUTPUT_PRICE,
    )
    result = gateway.complete(REQUEST)
    assert result.fallback_used
    assert result.estimated_cost_usd == 0.0


def test_settings_read_prices_from_the_environment(monkeypatch):
    monkeypatch.setenv("LOSS_DESK_BEDROCK_INPUT_USD_PER_1K", " 0.00006 ")
    monkeypatch.setenv("LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K", "0.00024")
    settings = Settings.from_env()
    assert settings.bedrock_input_usd_per_1k == pytest.approx(INPUT_PRICE)
    assert settings.bedrock_output_usd_per_1k == pytest.approx(OUTPUT_PRICE)


def test_prices_default_to_unset():
    settings = Settings.from_env()
    assert settings.bedrock_input_usd_per_1k is None
    assert settings.bedrock_output_usd_per_1k is None


@pytest.mark.parametrize("raw", ["", "  ", "abc", "-0.1", "nan", "inf", "$0.00006"])
def test_bad_price_values_are_ignored_and_never_raise(monkeypatch, raw):
    monkeypatch.setenv("LOSS_DESK_BEDROCK_INPUT_USD_PER_1K", raw)
    assert Settings.from_env().bedrock_input_usd_per_1k is None


def test_build_brief_gateway_passes_the_prices_through():
    settings = Settings(
        model_provider="bedrock",
        bedrock_model_id=MODEL_ID,
        aws_region=REGION,
        bedrock_input_usd_per_1k=INPUT_PRICE,
        bedrock_output_usd_per_1k=OUTPUT_PRICE,
    )
    gateway = build_brief_gateway(
        settings, client_factory=lambda region: StubClient(response=_ok_response())
    )
    assert isinstance(gateway, BedrockGateway)
    assert gateway.complete(REQUEST).estimated_cost_usd == pytest.approx(EXPECTED)


def test_price_setting_names_stay_clear_of_secret_words():
    names = {"bedrock_input_usd_per_1k", "bedrock_output_usd_per_1k"}
    assert names <= set(Settings.__dataclass_fields__)
    assert not any("token" in name or "key" in name for name in names)
