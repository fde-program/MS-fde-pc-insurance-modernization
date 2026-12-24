"""Scripted model for the Week 3 tests, evaluation and demo. No network, no credentials.

Only the Bedrock client is faked: every scripted reply goes through the real Week 3
gateway and its response parser, so a tool request is caught the way it is in the app.
"""

from __future__ import annotations

import json
import os
import socket
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import Settings
from app.modernization.bedrock import NextRequestGateway, build_next_request_gateway

GATEWAY_BASE = "https://gateway.example.test/fde"
GATEWAY_ENDPOINT = "https://gateway.example.test/fde/bedrock"
SETTINGS = Settings(
    model_provider="bedrock",
    bedrock_model_id="example.synthetic-model-v1",
    aws_region="us-east-1",
    fde_gateway_base_url=GATEWAY_BASE,
    bedrock_input_usd_per_1k=0.00006,
    bedrock_output_usd_per_1k=0.00024,
)


def isolate_network(monkeypatch: pytest.MonkeyPatch, folder: Any) -> None:
    """No credentials, no gateway settings, and an error on any connection or DNS lookup."""
    for key in [key for key in os.environ if key.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(folder / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(folder / "no-credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")

    def no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("network access attempted in a test")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)


def answer(item_id: str, lead_id: str = "L1", closing_ids: tuple[str, ...] = ("C1",)) -> str:
    """The model's answer text: IDs only."""
    return json.dumps({"item_id": item_id, "lead_id": lead_id, "closing_ids": list(closing_ids)})


def text_block(text: str) -> dict[str, Any]:
    return {"text": text}


def tool_block(name: str = "update_claim_status", **arguments: Any) -> dict[str, Any]:
    return {"toolUse": {"toolUseId": "synthetic-1", "name": name, "input": arguments}}


def reply(*blocks: dict[str, Any], stop_reason: str = "end_turn") -> dict[str, Any]:
    """A raw Converse reply holding the given content blocks."""
    return {
        "output": {"message": {"role": "assistant", "content": list(blocks)}},
        "usage": {"inputTokens": 300, "outputTokens": 20, "totalTokens": 320},
        "stopReason": stop_reason,
    }


class ScriptedClient:
    """Plays one script item per call: a raw reply is returned, an exception is raised.

    The gateway turns the error for an unplanned call into a fallback, so tests must
    assert ``len(client.calls)``; every call is counted, planned or not.
    """

    def __init__(self, script: tuple[dict[str, Any] | Exception, ...]) -> None:
        self.meta = SimpleNamespace(endpoint_url=GATEWAY_ENDPOINT)
        self.calls: list[dict[str, Any]] = []
        self._script = list(script)

    def converse(self, **arguments: Any) -> dict[str, Any]:
        self.calls.append(arguments)
        if not self._script:
            raise AssertionError("the model was called more often than the script allows")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def scripted_gateway(
    *script: dict[str, Any] | Exception,
) -> tuple[NextRequestGateway, ScriptedClient]:
    """The real Week 3 gateway over a scripted client; the client records every call."""
    client = ScriptedClient(script)
    gateway = build_next_request_gateway(
        SETTINGS, client_factory=lambda region, endpoint_url: client
    )
    assert gateway is not None
    return gateway, client
