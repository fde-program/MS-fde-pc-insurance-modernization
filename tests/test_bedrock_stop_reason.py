"""Trainer review: a reply that did not finish is a named fallback, not a withholding.

Bedrock reports why the model stopped in ``stopReason``. A reply cut off at the
output token limit is usually broken JSON; without this check it reached the
output guard and was shown as "did not pass safety checks". Stubbed clients only.
"""

from __future__ import annotations

import logging
import os
import socket

import pytest

from app.modernization import bedrock
from app.modernization.claim_brief import fallback_reason_text
from app.modernization.claim_brief_model import generate_answers
from tests.test_bedrock_gateway import REQUEST, StubClient, _gateway, _ok_response

CUT_OFF = '{"answers": [{"question": "evidence", "statements": [{"text": "E1 is'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for key in [key for key in os.environ if key.startswith("AWS_")]:
        monkeypatch.delenv(key, raising=False)

    def no_network(*args, **kwargs):
        raise AssertionError("network access attempted in a test")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)


def _stopped(reason, text=CUT_OFF):
    response = _ok_response(text)
    response["stopReason"] = reason
    return response


@pytest.mark.parametrize(
    ("stop_reason", "reason"),
    [
        ("max_tokens", bedrock.OUTPUT_TRUNCATED),
        ("guardrail_intervened", bedrock.CONTENT_FILTERED),
        ("content_filtered", bedrock.CONTENT_FILTERED),
    ],
)
def test_an_unfinished_reply_is_a_named_fallback(stop_reason, reason, caplog):
    caplog.set_level(logging.DEBUG)
    result = _gateway(StubClient(response=_stopped(stop_reason))).complete(REQUEST)
    assert result.fallback_used
    assert result.fallback_reason == reason
    assert result.output_text == ""
    # The tokens were still spent, so they are still reported.
    assert (result.input_units, result.output_units) == (812, 143)
    assert f"reason={reason}" in caplog.text
    assert "E1 is" not in caplog.text


@pytest.mark.parametrize("stop_reason", ["end_turn", "stop_sequence", None])
def test_a_finished_reply_is_returned(stop_reason):
    response = _ok_response('{"answers": []}')
    if stop_reason is None:
        del response["stopReason"]
    else:
        response["stopReason"] = stop_reason
    result = _gateway(StubClient(response=response)).complete(REQUEST)
    assert result.fallback_used is False
    assert result.output_text == '{"answers": []}'


@pytest.mark.parametrize("usage", [None, {}, {"inputTokens": "x", "outputTokens": -1}])
def test_a_truncated_reply_with_odd_usage_still_falls_back(usage):
    response = _stopped("max_tokens")
    if usage is None:
        del response["usage"]
    else:
        response["usage"] = usage
    result = _gateway(StubClient(response=response)).complete(REQUEST)
    assert result.fallback_reason == bedrock.OUTPUT_TRUNCATED
    assert (result.input_units, result.output_units) == (0, 0)


def test_new_reasons_have_their_own_plain_sentence():
    generic = fallback_reason_text(bedrock.SERVICE_ERROR)
    truncated = fallback_reason_text(bedrock.OUTPUT_TRUNCATED)
    filtered = fallback_reason_text(bedrock.CONTENT_FILTERED)
    assert len({generic, truncated, filtered}) == 3
    assert "safety" not in truncated.lower()


def test_a_truncated_brief_is_a_fallback_not_withheld(app):
    claim = app.state.repositories.get_claim("JVM-CL-260014")
    gateway = _gateway(StubClient(response=_stopped("max_tokens")))
    outcome = generate_answers(claim, gateway)
    assert outcome.state == "fallback"
    assert outcome.reason == bedrock.OUTPUT_TRUNCATED
    assert outcome.guard is None
