"""NR-02 criteria 5 and 6: the live check script, tested offline with a scripted client."""

from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.modernization import bedrock
from app.modernization.bedrock import build_next_request_gateway
from scripts import next_request_live_check as check
from tests.next_request_fakes import (
    GATEWAY_BASE,
    SETTINGS,
    ScriptedClient,
    answer,
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)

GOOD = answer(check.ITEM_ID, "S1", ("E1",))


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    isolate_network(monkeypatch, tmp_path)


def _complete_configuration(monkeypatch):
    monkeypatch.setenv("LOSS_DESK_MODEL_PROVIDER", "bedrock")
    monkeypatch.setenv("LOSS_DESK_BEDROCK_MODEL_ID", "example.synthetic-model-v1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("FDE_GATEWAY_BASE_URL", GATEWAY_BASE)
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic-token-marker-not-a-key")


def _forbidden(*args, **kwargs):
    raise AssertionError("this path must not be reached")


def _run(tmp_path, *script, seconds=1.5):
    gateway, client = scripted_gateway(*script)
    ticks = iter((10.0, 10.0 + seconds))
    code = check.live_check(gateway, tmp_path, clock=lambda: next(ticks))
    (path,) = tmp_path.glob("live-check-*.json")
    assert len(client.calls) == 1
    return code, json.loads(path.read_text(encoding="utf-8")), client


def test_the_prompt_states_the_format_and_shows_one_raw_json_example():
    request = check.build_request()
    assert request.prompt_version == check.PROMPT_VERSION == "next-request-live-check-v2"
    lines = request.instructions.splitlines()
    assert lines[0].endswith("Reply with one JSON object only.")
    assert lines[1] == "The first character of your reply must be { and the last must be }."
    assert lines[2] == "Write plain text, not Markdown, with nothing before or after the object."
    for key in check.KEYS:
        assert f'- "{key}": ' in request.instructions
    assert "never write the phrases themselves" in request.instructions
    # The example comes last and is itself what the check calls raw JSON; no fence is shown.
    assert lines[-1] == check.EXAMPLE_REPLY
    assert set(check.parse_answer(check.EXAMPLE_REPLY)) == check.KEYS
    assert "`" not in request.instructions + request.input_text


def test_the_example_shares_no_id_with_the_real_input():
    example = check.parse_answer(check.EXAMPLE_REPLY)
    ids = {example["item_id"], example["lead_id"], *example["closing_ids"]}
    assert len(ids) == 3
    assert ids.isdisjoint({check.ITEM_ID, *check.LEADS, *check.CLOSINGS})


def test_copying_the_example_fails_the_check(tmp_path):
    code, record, _ = _run(tmp_path, reply(text_block(check.EXAMPLE_REPLY)))
    assert code == 1
    assert record["checks"]["json_with_exact_keys"] and not record["checks"]["ids_valid"]


@pytest.mark.parametrize("lead", check.LEADS)
@pytest.mark.parametrize("closings", [(), ("E1",), ("E2",), ("E1", "E2"), ("E2", "E1")])
def test_raw_json_with_any_permitted_ids_passes(tmp_path, lead, closings):
    raw = answer(check.ITEM_ID, lead, closings)
    code, record, _ = _run(tmp_path, reply(text_block(raw)))
    assert code == 0 and record["passed"]
    assert record["prompt_version"] == check.PROMPT_VERSION


def test_a_good_answer_passes_every_point(tmp_path):
    code, record, client = _run(tmp_path, reply(text_block(GOOD)))
    assert code == 0 and record["passed"] and all(record["checks"].values())
    assert record["latency_ms"] == 1500
    assert (record["input_tokens"], record["output_tokens"]) == (300, 20)
    assert record["estimated_cost_usd"] > 0
    assert len(client.calls) == 1 and "toolConfig" not in client.calls[0]


@pytest.mark.parametrize(
    ("raw", "failed"),
    [
        ("not json", "json_with_exact_keys"),
        # B2: the whole reply must be one raw JSON object with no repeated key.
        (f"```json\n{GOOD}\n```", "json_with_exact_keys"),
        (f"```\n{GOOD}\n```", "json_with_exact_keys"),
        (f"```json\n{GOOD}", "json_with_exact_keys"),
        (f"{GOOD}\n```", "json_with_exact_keys"),
        (f"Here it is: {GOOD}", "json_with_exact_keys"),
        (f"{GOOD} {GOOD}", "json_with_exact_keys"),
        (f"[{GOOD}]", "json_with_exact_keys"),
        (GOOD[:-1], "json_with_exact_keys"),
        ('{"lead_id": "bad", ' + GOOD[1:], "json_with_exact_keys"),
        ('{"lead_id": "S1", ' + GOOD[1:], "json_with_exact_keys"),
        ("null", "json_with_exact_keys"),
        pytest.param("[" * 100_000, "json_with_exact_keys", id="deeply nested"),
        ('{"item_id": "sample_item", "lead_id": "S1"}', "json_with_exact_keys"),
        (GOOD[:-1] + ', "note": "x"}', "json_with_exact_keys"),
        (answer("other_item", "S1", ()), "ids_valid"),
        (answer(check.ITEM_ID, "Please send", ()), "ids_valid"),
        (answer(check.ITEM_ID, "S1", ("E1", "E1")), "ids_valid"),
        ('{"item_id": "sample_item", "lead_id": ["S1"], "closing_ids": []}', "ids_valid"),
        ('{"item_id": "sample_item", "lead_id": "S1", "closing_ids": [["E1"]]}', "ids_valid"),
        ('{"item_id": "sample_item", "lead_id": "S1", "closing_ids": "E1"}', "ids_valid"),
    ],
)
def test_a_wrong_answer_fails_its_point_and_is_not_stored(tmp_path, capsys, raw, failed):
    code, record, _ = _run(tmp_path, reply(text_block(raw)))
    assert code == 1 and not record["passed"] and not record["checks"][failed]
    out = capsys.readouterr().out
    assert "Rerun once" in out
    assert raw not in out and raw not in json.dumps(record)


def test_a_tool_request_fails_with_its_reason(tmp_path):
    code, record, _ = _run(tmp_path, reply(text_block(GOOD), tool_block()))
    assert code == 1
    assert record["failure_reason"] == "unexpected_tool_request"


def test_a_slow_answer_and_missing_usage_fail(tmp_path):
    raw = {**reply(text_block(GOOD)), "usage": {"inputTokens": 0, "outputTokens": 0}}
    code, record, _ = _run(tmp_path, raw, seconds=25.1)
    assert code == 1
    assert not record["checks"]["within_time_limit"]
    assert not record["checks"]["usage_reported"]


def test_missing_prices_are_recorded_as_not_estimated(tmp_path):
    gateway, _ = scripted_gateway(reply(text_block(GOOD)))
    gateway.input_usd_per_1k = None
    assert check.live_check(gateway, tmp_path) == 0
    (path,) = tmp_path.glob("live-check-*.json")
    assert json.loads(path.read_text(encoding="utf-8"))["estimated_cost_usd"] == "not estimated"


def test_a_code_fence_is_rejected_and_named_in_the_record(tmp_path):
    code, record, _ = _run(tmp_path, reply(text_block(f"```json\n{GOOD}\n```")))
    assert code == 1 and record["code_fence_used"]
    assert not record["checks"]["ids_valid"]


@pytest.mark.parametrize("stop_reason", ["malformed_model_output", "something_new", None])
def test_an_unfinished_reply_fails_the_check(tmp_path, stop_reason):
    code, record, _ = _run(tmp_path, reply(text_block(GOOD), stop_reason=stop_reason))
    assert code == 1 and record["failure_reason"] == "malformed_response"


def test_an_endpoint_mismatch_is_reported_as_not_verified(tmp_path):
    client = ScriptedClient((reply(text_block(GOOD)),))
    client.meta.endpoint_url = "https://elsewhere.example.test/bedrock"
    gateway = build_next_request_gateway(SETTINGS, client_factory=lambda *a, **k: client)
    assert check.live_check(gateway, tmp_path) == 1
    (path,) = tmp_path.glob("live-check-*.json")
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["checks"]["gateway_endpoint_verified"] is False
    assert record["failure_reason"] == "not_configured"
    assert client.calls == []
    assert "elsewhere" not in path.read_text(encoding="utf-8")


def test_an_unusable_output_folder_stops_before_the_call(tmp_path):
    blocked = tmp_path / "a-file"
    blocked.write_text("x", encoding="utf-8")
    gateway, client = scripted_gateway(reply(text_block(GOOD)))
    with pytest.raises(OSError):
        check.live_check(gateway, blocked)
    assert client.calls == []


def test_the_default_is_a_dry_run_without_a_gateway(tmp_path, monkeypatch, capsys):
    # Even with everything configured, a dry run reads no settings and builds nothing.
    _complete_configuration(monkeypatch)
    monkeypatch.setattr(Settings, "from_env", _forbidden)
    monkeypatch.setattr(check, "build_next_request_gateway", _forbidden)
    monkeypatch.setattr(check, "live_check", _forbidden)
    monkeypatch.setattr(bedrock, "default_client_factory", _forbidden)
    monkeypatch.setattr(check, "_inside_local", lambda path: True)
    assert check.main(["--out", str(tmp_path)]) == 0
    assert check.ITEM_ID in (tmp_path / "dry-run-request.txt").read_text(encoding="utf-8")
    assert [path.name for path in tmp_path.iterdir()] == ["dry-run-request.txt"]
    assert "no call made" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["--l", "--li", "--liv", "--LIVE", "-l", "live", "--live=1"])
def test_only_the_exact_live_flag_is_accepted(tmp_path, monkeypatch, flag):
    _complete_configuration(monkeypatch)
    monkeypatch.setattr(check, "live_check", _forbidden)
    monkeypatch.setattr(check, "dry_run", _forbidden)
    monkeypatch.setattr(check, "_inside_local", lambda path: True)
    with pytest.raises(SystemExit) as stopped:
        check.main([flag, "--out", str(tmp_path)])
    assert stopped.value.code == 2
    assert list(tmp_path.iterdir()) == []


def test_the_exact_live_flag_starts_one_live_check(tmp_path, monkeypatch):
    _complete_configuration(monkeypatch)
    started = []
    monkeypatch.setattr(check, "live_check", lambda gateway, out: started.append(out) or 0)
    monkeypatch.setattr(check, "_inside_local", lambda path: True)
    assert check.main(["--live", "--out", str(tmp_path)]) == 0
    assert started == [tmp_path]


def test_live_without_configuration_stops_before_any_call(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "_inside_local", lambda path: True)
    monkeypatch.setenv("LOSS_DESK_MODEL_PROVIDER", "bedrock")
    monkeypatch.delenv("FDE_GATEWAY_BASE_URL", raising=False)
    assert check.main(["--live", "--out", str(tmp_path)]) == 2
    assert list(tmp_path.iterdir()) == []


def test_output_outside_local_is_refused(tmp_path):
    assert check.main(["--out", str(tmp_path)]) == 2
