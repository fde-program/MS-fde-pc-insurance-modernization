"""NR-05: run record, cost budget and retention. Temporary databases only."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest
from botocore.exceptions import ReadTimeoutError
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, transaction
from app.main import create_app
from app.modernization import next_request_store as store
from app.modernization.bedrock import BedrockGateway
from app.modernization.contracts import ModelRequest, ModelResult
from app.modernization.next_request_access import authorize_claim
from app.modernization.next_request_rules import assess
from app.repositories import Repositories
from app.seed import TABLES_IN_DELETE_ORDER, seed_database
from app.services.common import record_audit
from scripts import purge_next_requests, upgrade_schema
from tests.next_request_access_support import FIRST_ADJUSTER, FIRST_CLAIM
from tests.next_request_fakes import (
    SETTINGS as GATEWAY_SETTINGS,
)
from tests.next_request_fakes import (
    ScriptedClient,
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)

DRIVER_CLAIM = "JVM-CL-260015"
NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
NOTE = "Synthetic note text zebra-4711"
REASON = "Synthetic rejection reason walrus-8152"
WORST_CASE = 408  # Nova Lite: 6,000 x 0.00006 / 1,000 + 200 x 0.00024 / 1,000 USD
PROMPT = "next-request-v1"


@pytest.fixture
def settings(tmp_path):
    settings = Settings(
        database_path=tmp_path / "store.db",
        session_secret="test-only-secret",  # noqa: S106
        model_provider="bedrock",
        bedrock_model_id="us.amazon.nova-lite-v1:0",
        bedrock_input_usd_per_1k=0.00006,
        bedrock_output_usd_per_1k=0.00024,
    )
    seed_database(settings.database_path)
    return settings


def begin(settings, claim_number=DRIVER_CLAIM, line_id="B1", now=NOW, **extra):
    """Start a run the way NR-08 will: access, records and insert in one transaction."""
    with transaction(settings.database_path) as connection:
        access = authorize_claim(connection, FIRST_ADJUSTER, claim_number)
        claim = Repositories(settings.database_path).get_claim(claim_number)
        return store.start_run(
            connection, settings, access, assess(claim), line_id,
            prompt_version=PROMPT, now=now, **extra,
        )  # fmt: skip


def finish(settings, run, **extra):
    with transaction(settings.database_path) as connection:
        store.finish_run(connection, run, **extra)


def rows(settings, table) -> list[dict]:
    connection = sqlite3.connect(settings.database_path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table}")]  # noqa: S608
    finally:
        connection.close()


def everything(settings) -> dict[str, list[dict]]:
    names = [row["name"] for row in rows(settings, "sqlite_master") if row["type"] == "table"]
    return {name: rows(settings, name) for name in names}


def audits(settings, action) -> list[dict]:
    found = [row for row in rows(settings, "audit_log") if row["action"] == action]
    return [row | {"details": json.loads(row["details_json"])} for row in found]


def ledger(settings) -> list[tuple[int, int]]:
    return [
        (row["charged_microusd"], row["attempts"])
        for row in rows(settings, "next_request_cost_ledger")
    ]


def set_ledger(settings, claim_id, charged) -> None:
    with transaction(settings.database_path) as connection:
        connection.execute(
            "INSERT INTO next_request_cost_ledger VALUES (?, ?, 1, '2026-01-01T00:00:00.000Z')",
            (claim_id, charged),
        )


def answer(**changes) -> ModelResult:
    return ModelResult(
        **{
            "provider": "bedrock", "model": "m", "output_text": "never stored",
            "input_units": 214, "output_units": 29, "estimated_cost_usd": 0.0000198,
            "fallback_used": False, "reported_units": (214, 29),
        }
        | changes
    )  # fmt: skip


def together(*calls):
    """Run the calls at the same moment on their own connections; return results or errors."""
    barrier = threading.Barrier(len(calls))

    def go(call):
        barrier.wait()
        try:
            return call()
        except store.RunRefused as exc:
            return exc.reason

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(go, calls))


# Criterion 1: run start -------------------------------------------------------------------


def test_concurrent_starts_on_one_claim_give_one_run(settings):
    results = together(*[lambda: begin(settings)] * 6)
    assert results.count(store.RUN_IN_PROGRESS) == 5
    stored = rows(settings, "next_request_runs")
    assert [row["status"] for row in stored] == ["RUNNING"]
    assert len(audits(settings, "next_request.run_started")) == 1  # a refusal writes nothing


def test_runs_on_different_claims_do_not_block_each_other(settings):
    begin(settings)
    begin(settings, FIRST_CLAIM)
    assert len(rows(settings, "next_request_runs")) == 2


@pytest.mark.parametrize(
    ("age", "blocked"),
    [
        (timedelta(0), True),
        (timedelta(seconds=89, milliseconds=999), True),
        (timedelta(seconds=90), False),
        (timedelta(hours=5), False),
    ],
)
def test_only_a_running_run_younger_than_90_seconds_blocks(settings, age, blocked):
    old = begin(settings)
    if blocked:
        with pytest.raises(store.RunRefused, match=store.RUN_IN_PROGRESS):
            begin(settings, now=NOW + age)
        return
    with connect(settings.database_path) as connection:
        shown = store.latest_run(connection, old.claim_id, now=NOW + age)
    assert (shown["status"], shown["state"]) == ("RUNNING", store.DID_NOT_FINISH)
    begin(settings, now=NOW + age)
    assert [row["status"] for row in rows(settings, "next_request_runs")] == ["RUNNING"] * 2


def test_a_finished_run_does_not_block(settings):
    finish(settings, begin(settings), failure_code="timeout")
    assert begin(settings)


def test_a_start_that_fails_later_in_the_transaction_leaves_nothing(settings, monkeypatch):
    before = everything(settings)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "record_audit", broken)
    with pytest.raises(sqlite3.OperationalError):
        begin(settings)
    assert everything(settings) == before


def test_a_refused_actor_or_a_line_not_offered_starts_nothing(settings):
    claim = Repositories(settings.database_path).get_claim(FIRST_CLAIM)
    before = everything(settings)
    with transaction(settings.database_path) as connection:
        refused = authorize_claim(connection, "maya.chen", FIRST_CLAIM)
        allowed = authorize_claim(connection, FIRST_ADJUSTER, FIRST_CLAIM)
        with pytest.raises(PermissionError):
            store.start_run(
                connection, settings, refused, assess(claim), "B1", prompt_version=PROMPT
            )
        for line_id in ("A", "B9", ""):  # A is not offered on this claim
            with pytest.raises(ValueError, match="offered"):
                store.start_run(
                    connection, settings, allowed, assess(claim), line_id, prompt_version=PROMPT
                )
    assert everything(settings) == before


# Criterion 2: explanation snapshot ----------------------------------------------------------


def test_the_explanation_says_why_without_free_text(settings):
    run = begin(settings, line_id="A", intake_state="raised", intake_reason="missing")
    stored = rows(settings, "next_request_runs")[0]
    assert json.loads(stored["explanation_json"]) == {
        "line": "A",
        "table_version": "0.4",
        "item_id": "A",
        "audience": "evidence reviewer",
        "selected_by": "adjuster",
        "evidence": [{"ref": "JVM-EV-260043", "category": "statement", "status": "RECEIVED"}],
        "coverage": "available",
        "findings": [
            {"code": "awaiting_review", "ref": "JVM-EV-260043", "owner": "evidence reviewer"}
        ],
        "intake": {"state": "raised", "reason": "missing"},
        "observed_at": "2026-12-23T12:00:00.000Z",
        "prompt_version": PROMPT,
        "model": "us.amazon.nova-lite-v1:0",
        "fingerprint": run.fingerprint,
    }
    assert stored["fingerprint"] == run.fingerprint and run.fingerprint.startswith("fp1:")
    claim = Repositories(settings.database_path).get_claim(DRIVER_CLAIM)
    private = [claim["summary"], claim["location"], claim["holder_name"], claim["legacy_case_ref"]]
    private += [value for item in claim["evidence"] for value in (item["title"], item["body"])]
    dump = json.dumps([stored, audits(settings, "next_request.run_started")])
    assert all(private) and not [value for value in private if value in dump]


def test_the_explanation_stays_when_the_claim_changes(settings):
    begin(settings, line_id="A")
    before = rows(settings, "next_request_runs")
    with transaction(settings.database_path) as connection:
        connection.execute("UPDATE evidence SET status = 'VERIFIED'")
    assert rows(settings, "next_request_runs") == before


def test_the_run_context_comes_from_the_server_records(settings, monkeypatch):
    monkeypatch.setattr(store.time, "monotonic", lambda: 1000.0)
    run = begin(settings)
    assert (run.claim_number, run.actor_id, run.line_id) == (DRIVER_CLAIM, FIRST_ADJUSTER, "B1")
    assert run.deadline == 1045.0
    assert (run.max_input_tokens, run.max_output_tokens) == (6000, 200)
    assert run.attempt_microusd == WORST_CASE


# Criteria 3 and 6: the claim budget ---------------------------------------------------------


def test_each_attempt_is_charged_at_its_worst_case_first(settings):
    run = begin(settings)
    assert store.charge_attempt(settings.database_path, run) == 1
    assert ledger(settings) == [(WORST_CASE, 1)]  # charged although no result exists yet
    attempts = json.loads(rows(settings, "next_request_runs")[0]["attempts_json"])
    assert attempts == [{"attempt": 1, "status": "started", "charged_microusd": WORST_CASE}]
    assert store.charge_attempt(settings.database_path, run) == 2
    with pytest.raises(store.RunRefused, match=store.ATTEMPT_LIMIT):
        store.charge_attempt(settings.database_path, run)
    assert ledger(settings) == [(2 * WORST_CASE, 2)]


@pytest.mark.parametrize(("room", "allowed"), [(WORST_CASE, True), (WORST_CASE - 1, False)])
def test_the_budget_may_be_reached_but_not_passed(settings, room, allowed):
    run = begin(settings)
    start = store.CLAIM_BUDGET_MICROUSD - room
    set_ledger(settings, run.claim_id, start)
    before = everything(settings)
    if allowed:
        store.charge_attempt(settings.database_path, run)
        assert ledger(settings) == [(50_000, 2)]
    else:
        with pytest.raises(store.RunRefused, match=store.CLAIM_BUDGET_USED):
            store.charge_attempt(settings.database_path, run)
        assert everything(settings) == before


def test_concurrent_charges_never_pass_the_budget(settings):
    """An old run and its successor on one claim, with room for a single attempt."""
    old = begin(settings)
    new = begin(settings, now=NOW + timedelta(minutes=5))
    set_ledger(settings, old.claim_id, store.CLAIM_BUDGET_MICROUSD - WORST_CASE)
    path = settings.database_path
    results = together(*[lambda run=run: store.charge_attempt(path, run) for run in (old, new) * 2])
    assert results.count(store.CLAIM_BUDGET_USED) == 3 and results.count(1) == 1
    assert ledger(settings) == [(store.CLAIM_BUDGET_MICROUSD, 2)]


def test_concurrent_charges_of_one_run_are_counted_once_each(settings):
    run = begin(settings)
    path = settings.database_path
    results = together(*[lambda: store.charge_attempt(path, run)] * 5)
    assert sorted(map(str, results)) == ["1", "2", *[store.ATTEMPT_LIMIT] * 3]
    assert ledger(settings) == [(2 * WORST_CASE, 2)]


def test_the_budget_is_per_claim_and_lasts_over_runs_and_cleanup(settings):
    first = begin(settings)
    other = begin(settings, FIRST_CLAIM)
    store.charge_attempt(settings.database_path, first)
    store.charge_attempt(settings.database_path, other)
    finish(settings, first, failure_code="timeout")
    store.purge_expired(settings.database_path, now=NOW + timedelta(days=400))
    assert rows(settings, "next_request_runs") == []
    later = begin(settings, now=NOW + timedelta(days=400))
    store.charge_attempt(settings.database_path, later)
    assert sorted(ledger(settings)) == [(WORST_CASE, 1), (2 * WORST_CASE, 2)]


def test_a_run_that_is_over_cannot_be_charged_recorded_or_finished_again(settings):
    run = begin(settings)
    store.charge_attempt(settings.database_path, run)
    finish(settings, run, failure_code="timeout")
    before = everything(settings)
    path = settings.database_path
    for call in (
        lambda: store.charge_attempt(path, run),
        lambda: store.record_attempt(path, run, 1, answer(), 5),
        lambda: finish(settings, run),
        lambda: store.charge_attempt(path, replace(run, run_id="unknown")),
        lambda: store.charge_attempt(path, replace(run, claim_id=run.claim_id + 1)),
    ):
        with pytest.raises(store.RunRefused, match=store.RUN_NOT_ACTIVE):
            call()
    assert everything(settings) == before


def test_a_locked_database_charges_nothing(settings, monkeypatch):
    run = begin(settings)

    def impatient(path):
        connection = connect(path)
        connection.execute("PRAGMA busy_timeout = 50")
        return connection

    monkeypatch.setattr("app.db.connect", impatient)
    blocker = connect(settings.database_path)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.charge_attempt(settings.database_path, run)
    finally:
        blocker.rollback()
        blocker.close()
    assert ledger(settings) == []


# Criterion 4: prices ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("per_input", "per_output", "expected"),
    [
        (0.00006, 0.00024, store.CostCheck(WORST_CASE)),
        (0.0008, 0.001, store.CostCheck(5000)),  # two attempts cost exactly USD 0.01
        (0.0008, 0.0010001, store.CostCheck(problem=store.PRICE_OVER_RUN_LIMIT)),
        (0.0000001, 0.0000001, store.CostCheck(1)),  # rounded up, never down to free
        *[
            (price, 0.00024, store.CostCheck(problem=store.PRICES_NOT_SET))
            for price in (None, 0.0, -1.0, float("nan"), float("inf"))
        ],
        (0.00006, None, store.CostCheck(problem=store.PRICES_NOT_SET)),
        (0.00006, 0.0, store.CostCheck(problem=store.PRICES_NOT_SET)),
    ],
)
def test_the_worst_case_comes_from_the_caps_and_prices(settings, per_input, per_output, expected):
    settings = replace(
        settings, bedrock_input_usd_per_1k=per_input, bedrock_output_usd_per_1k=per_output
    )
    assert store.check_costs(settings) == expected
    if expected.problem:
        before = everything(settings)
        with pytest.raises(store.RunRefused, match=expected.problem):
            begin(settings)
        assert everything(settings) == before


@pytest.mark.parametrize(
    ("changes", "problem", "logged"),
    [
        ({}, "", False),
        ({"bedrock_input_usd_per_1k": None}, store.PRICES_NOT_SET, True),
        ({"bedrock_input_usd_per_1k": 1.0}, store.PRICE_OVER_RUN_LIMIT, True),
        # The default application has no model, so a missing price is not worth a warning.
        ({"bedrock_input_usd_per_1k": None, "model_provider": "none"}, "prices_not_set", False),
    ],
)
def test_the_price_check_runs_at_start_up(settings, caplog, changes, problem, logged):
    app = create_app(replace(settings, **changes))
    with caplog.at_level(logging.WARNING), TestClient(app) as client:
        assert client.get("/welcome").status_code == 200
    assert app.state.next_request_costs.problem == problem
    assert (f"event=ai_drafting_unavailable reason={problem}" in caplog.text) is logged


# Criteria 5 and 9: actual use and audit -----------------------------------------------------


def test_actual_use_is_stored_and_never_changes_the_ledger(settings):
    run = begin(settings)
    path = settings.database_path
    store.charge_attempt(path, run)
    unknown = answer(
        fallback_used=True, fallback_reason="throttled", input_units=0, output_units=0,
        estimated_cost_usd=0.0, reported_units=(None, None),
    )  # fmt: skip
    store.record_attempt(path, run, 1, unknown, 900)
    store.charge_attempt(path, run)
    store.record_attempt(path, run, 2, answer(), 2283)
    for number in (0, 2, 3):  # not charged, or already recorded
        with pytest.raises(ValueError, match="charged attempt"):
            store.record_attempt(path, run, number, answer(), 1)
    assert ledger(settings) == [(2 * WORST_CASE, 2)]
    stored = rows(settings, "next_request_runs")[0]
    assert json.loads(stored["attempts_json"]) == [
        {
            "attempt": 1, "status": "throttled", "charged_microusd": WORST_CASE,
            "latency_ms": 900, "input_tokens": None, "output_tokens": None,
            "estimated_cost_usd": None,
        },
        {
            "attempt": 2, "status": "ok", "charged_microusd": WORST_CASE, "latency_ms": 2283,
            "input_tokens": 214, "output_tokens": 29, "estimated_cost_usd": 0.0000198,
        },
    ]  # fmt: skip
    assert "never stored" not in json.dumps(stored)  # the model's reply


def test_start_and_finish_are_audited_under_one_run_id(settings, monkeypatch):
    clock = iter([100.0, 103.5])
    monkeypatch.setattr(store.time, "monotonic", lambda: next(clock))
    run = begin(settings)
    store.charge_attempt(settings.database_path, run)
    store.record_attempt(settings.database_path, run, 1, answer(), 2283)
    store.charge_attempt(settings.database_path, run)  # dies without a result
    finish(settings, run, failure_code="timeout", tool_executions=2)
    [started] = audits(settings, "next_request.run_started")
    [finished] = audits(settings, "next_request.run_finished")
    for row in (started, finished):
        assert (row["actor_id"], row["entity_type"]) == (FIRST_ADJUSTER, "claim")
        assert row["entity_id"] == DRIVER_CLAIM and row["created_at"].endswith("Z")
    shared = {"run_id": run.run_id, "claim_number": DRIVER_CLAIM}
    assert started["details"] == shared | {"table_version": "0.4", "line": "B1"}
    assert finished["details"] == shared | {
        "outcome": "NO_DRAFT", "failure_code": "timeout", "model_attempts": 2,
        "tool_executions": 2, "latency_ms": 3500, "estimated_cost_usd": None,
        "known_cost_usd": 0.0000198, "attempts_with_unknown_cost": 1,
    }  # fmt: skip
    stored = rows(settings, "next_request_runs")[0]
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "timeout")
    assert (stored["latency_ms"], stored["tool_executions"]) == (3500, 2)


# The real NR-02 gateway and parser feed the store; only the Bedrock client is scripted.
VALID = text_block('{"item_id": "B1", "lead_id": "L1", "closing_ids": ["C1"]}')
REQUEST = ModelRequest(feature="next_request", prompt_version=PROMPT, input_text="synthetic")
FULL_COST = 0.0000228  # 300 x 0.00006 / 1,000 + 20 x 0.00024 / 1,000 USD


def with_usage(usage, *blocks) -> dict:
    return {**reply(*(blocks or (VALID,))), "usage": usage}


@pytest.mark.parametrize(
    ("raw", "status", "tokens", "cost"),
    [
        (reply(VALID), "ok", (300, 20), FULL_COST),
        (with_usage({"inputTokens": 0, "outputTokens": 0}), "ok", (0, 0), 0.0),
        # Usage was reported, but the content cannot be used: the usage still counts.
        (reply(VALID, tool_block()), "unexpected_tool_request", (300, 20), FULL_COST),
        (reply(VALID, stop_reason="max_tokens"), "output_truncated", (300, 20), FULL_COST),
        (reply(VALID, stop_reason="odd"), "malformed_response", (300, 20), FULL_COST),
        (reply(), "malformed_response", (300, 20), FULL_COST),
        (reply({"text": 7}), "malformed_response", (300, 20), FULL_COST),
        ({**reply(VALID), "output": None}, "malformed_response", (300, 20), FULL_COST),
        ({**reply(VALID), "output": {}}, "malformed_response", (300, 20), FULL_COST),
        # Half reported, or not validly reported: the cost is unknown.
        (with_usage({"inputTokens": 300}), "malformed_response", (300, None), None),
        (with_usage({"outputTokens": 20}), "malformed_response", (None, 20), None),
        *[
            (
                with_usage({"inputTokens": 300, "outputTokens": odd}),
                "malformed_response", (300, None), None,
            )
            for odd in (None, "20", 20.0, True, -1)
        ],
        (
            with_usage({"inputTokens": 300}, tool_block()),
            "unexpected_tool_request", (300, None), None,
        ),
        (with_usage(None), "malformed_response", (None, None), None),
        (with_usage("300"), "malformed_response", (None, None), None),
        (ReadTimeoutError(endpoint_url="https://example.test"), "timeout", (None, None), None),
    ],
)  # fmt: skip
def test_real_gateway_results_are_stored_as_reported(
    settings, tmp_path, monkeypatch, raw, status, tokens, cost
):
    isolate_network(monkeypatch, tmp_path)
    gateway, client = scripted_gateway(raw)
    run = begin(settings)
    number = store.charge_attempt(settings.database_path, run)
    result = gateway.complete(REQUEST)
    assert result.estimated_cost_usd == (cost or 0.0)  # half of the usage is never a cost
    store.record_attempt(settings.database_path, run, number, result, 12)
    finish(settings, run, failure_code="" if status == "ok" else status, tool_executions=2)
    assert len(client.calls) == 1
    stored = rows(settings, "next_request_runs")[0]
    assert json.loads(stored["attempts_json"]) == [
        {
            "attempt": 1, "status": status, "charged_microusd": WORST_CASE, "latency_ms": 12,
            "input_tokens": tokens[0], "output_tokens": tokens[1], "estimated_cost_usd": cost,
        }
    ]  # fmt: skip
    [finished] = audits(settings, "next_request.run_finished")
    assert finished["details"]["estimated_cost_usd"] == cost
    assert finished["details"]["known_cost_usd"] == (cost or 0)
    assert finished["details"]["attempts_with_unknown_cost"] == (1 if cost is None else 0)
    assert ledger(settings) == [(WORST_CASE, 1)]  # the charge does not depend on the report
    assert "update_claim_status" not in json.dumps([stored, finished])


def test_one_unknown_attempt_makes_the_run_total_unknown(settings, tmp_path, monkeypatch):
    isolate_network(monkeypatch, tmp_path)
    gateway, _ = scripted_gateway(with_usage({"inputTokens": 300}), reply(VALID))
    run = begin(settings)
    for _ in range(2):
        number = store.charge_attempt(settings.database_path, run)
        store.record_attempt(settings.database_path, run, number, gateway.complete(REQUEST), 12)
    finish(settings, run)
    details = audits(settings, "next_request.run_finished")[0]["details"]
    assert details["estimated_cost_usd"] is None
    assert (details["known_cost_usd"], details["attempts_with_unknown_cost"]) == (FULL_COST, 1)


def test_the_claim_brief_gateway_reports_as_before():
    """Same reply, base class: usage of an unreadable reply stays 0 there (Week 1 behaviour)."""
    for raw, units in ((reply(), (0, 0)), (reply(VALID), (300, 20))):
        client = ScriptedClient((raw,))
        gateway = BedrockGateway(
            GATEWAY_SETTINGS.bedrock_model_id, GATEWAY_SETTINGS.aws_region,
            client_factory=lambda region, client=client: client,
        )  # fmt: skip
        result = gateway.complete(REQUEST)
        assert (result.input_units, result.output_units) == units
        assert result.reported_units == (None, None)


def test_a_run_without_a_failure_ends_as_a_draft(settings):
    finish(settings, begin(settings), tool_executions=2)
    stored = rows(settings, "next_request_runs")[0]
    assert (stored["status"], stored["failure_code"]) == ("DRAFT", None)


def test_a_finish_that_cannot_be_audited_is_not_saved(settings, monkeypatch):
    run = begin(settings)
    before = everything(settings)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "record_audit", broken)
    with pytest.raises(sqlite3.OperationalError):
        finish(settings, run, failure_code="timeout")
    assert everything(settings) == before


# Criteria 7 and 8: retention ----------------------------------------------------------------


def add_reviewed_run(settings, started: datetime, claim_number=DRIVER_CLAIM, note=NOTE):
    """A rejected draft, written in the steps NR-08 and NR-09 will use."""
    run = begin(settings, claim_number, now=started)
    store.charge_attempt(settings.database_path, run)
    finish(settings, run, tool_executions=2)
    for change, values in (
        ("note_text = ?, phrase_ids_json = ?", (note, '["L1", "C1"]')),
        ("status = 'REJECTED', rejection_reason = ?, reviewed_by = ?", (REASON, FIRST_ADJUSTER)),
    ):
        with transaction(settings.database_path) as connection:
            connection.execute(
                f"UPDATE next_request_runs SET {change} WHERE run_id = ?",  # noqa: S608
                (*values, run.run_id),
            )
    return run


TICK = timedelta(milliseconds=1)


@pytest.mark.parametrize(
    ("age", "texts", "runs"),
    [
        (timedelta(days=90) - TICK, 0, 0),
        (timedelta(days=90), 1, 0),
        (timedelta(days=365) - TICK, 1, 0),
        (timedelta(days=365), 0, 1),
    ],
)
def test_cleanup_deletes_at_the_boundaries_and_nothing_else(settings, age, texts, runs):
    add_reviewed_run(settings, NOW - age)
    recent = add_reviewed_run(settings, NOW - timedelta(days=1), FIRST_CLAIM)
    before = everything(settings)
    expected = store.PurgeResult(texts=texts, runs=runs)
    assert store.purge_expired(settings.database_path, now=NOW, dry_run=True) == expected
    assert everything(settings) == before  # the dry run changes nothing
    assert store.purge_expired(settings.database_path, now=NOW) == expected
    after = everything(settings)
    old_runs = [row for row in after["next_request_runs"] if row["run_id"] != recent.run_id]
    assert len(old_runs) == 1 - runs
    if texts:
        cleared = {"note_text": None, "phrase_ids_json": None, "rejection_reason": None}
        assert old_runs[0] == before["next_request_runs"][0] | cleared
    elif not runs:
        assert old_runs[0] == before["next_request_runs"][0]
    assert after["next_request_runs"][-1] == before["next_request_runs"][-1]
    # Every other table, with claims, evidence, audit records and the cost ledger.
    del before["next_request_runs"], after["next_request_runs"]
    assert after == before
    assert len(after["next_request_cost_ledger"]) == 2 and after["audit_log"] and after["claims"]
    assert store.purge_expired(settings.database_path, now=NOW) == store.PurgeResult(0, 0)


@pytest.mark.parametrize("age", [timedelta(days=100), timedelta(days=400)])
def test_deleted_text_is_gone_from_the_database_file(settings, age):
    add_reviewed_run(settings, NOW - age)
    path = settings.database_path
    assert NOTE.encode() in path.read_bytes() and REASON.encode() in path.read_bytes()
    store.purge_expired(path, now=NOW)
    assert NOTE.encode() not in path.read_bytes() and REASON.encode() not in path.read_bytes()


def test_no_earlier_copy_of_deleted_text_stays_in_the_file(settings):
    """Saving and reviewing move a row inside the file; the places it left must be empty too."""
    old = [f"Synthetic note {number:02} heron" for number in range(12)]
    kept = [f"Synthetic note {number:02} otter" for number in range(12)]
    for note in old:
        add_reviewed_run(settings, NOW - timedelta(days=100), note=note)
    for note in kept:
        add_reviewed_run(settings, NOW, note=note)
    assert store.purge_expired(settings.database_path, now=NOW).texts == 12
    content = settings.database_path.read_bytes()
    assert [note for note in old if note.encode() in content] == []
    assert all(note.encode() in content for note in kept)


def test_expired_text_is_not_shown_before_the_cleanup_runs(settings):
    run = add_reviewed_run(settings, NOW)
    with connect(settings.database_path) as connection:
        shown = store.latest_run(connection, run.claim_id, now=NOW + timedelta(days=89))
        assert (shown["note_text"], shown["rejection_reason"]) == (NOTE, REASON)
        shown = store.latest_run(connection, run.claim_id, now=NOW + timedelta(days=90))
        assert shown["note_text"] is shown["rejection_reason"] is shown["phrase_ids_json"] is None
        assert store.latest_run(connection, run.claim_id + 1) is None


def test_a_failed_cleanup_deletes_nothing(settings):
    add_reviewed_run(settings, NOW - timedelta(days=400))
    add_reviewed_run(settings, NOW - timedelta(days=100), FIRST_CLAIM)
    with transaction(settings.database_path) as connection:
        connection.execute(
            "CREATE TRIGGER stop BEFORE UPDATE ON next_request_runs "
            "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
    before = everything(settings)
    with pytest.raises(sqlite3.IntegrityError):
        store.purge_expired(settings.database_path, now=NOW)
    assert everything(settings) == before


def test_times_are_utc_and_need_a_time_zone(settings):
    local = NOW.astimezone(timezone(timedelta(hours=-6)))
    begin(settings, now=local)
    assert rows(settings, "next_request_runs")[0]["started_at"] == "2026-12-23T12:00:00.000Z"
    with pytest.raises(ValueError, match="time zone"):
        store.purge_expired(settings.database_path, now=NOW.replace(tzinfo=None))


def test_start_up_cleans_an_existing_database(settings):
    add_reviewed_run(settings, datetime.now(UTC) - timedelta(days=400))
    add_reviewed_run(settings, datetime.now(UTC) - timedelta(days=100), FIRST_CLAIM)
    before = everything(settings)
    with TestClient(create_app(settings)):
        pass
    after = everything(settings)
    [left] = after.pop("next_request_runs")
    assert left["note_text"] is left["rejection_reason"] is None
    del before["next_request_runs"]
    assert after == before


def test_a_cleanup_error_does_not_stop_the_start(settings, monkeypatch, caplog):
    def broken(path):
        raise sqlite3.OperationalError(f"database is locked {DRIVER_CLAIM}")

    monkeypatch.setattr("app.main.purge_expired", broken)
    with caplog.at_level(logging.WARNING), TestClient(create_app(settings)) as client:
        assert client.get("/welcome").status_code == 200
    assert "next_request event=cleanup_failed error=OperationalError" in caplog.text
    assert DRIVER_CLAIM not in caplog.text


def test_start_up_without_seeding_never_creates_a_database(tmp_path, caplog):
    path = tmp_path / "absent" / "none.db"
    app = create_app(Settings(database_path=path, seed_on_start=False))
    with caplog.at_level(logging.WARNING), TestClient(app):
        pass
    assert not path.parent.exists() and "error=FileNotFoundError" in caplog.text


# The cleanup command ------------------------------------------------------------------------


def test_the_command_shows_counts_and_then_deletes(settings, monkeypatch, capsys):
    monkeypatch.setenv("LOSS_DESK_DB", str(settings.database_path))
    add_reviewed_run(settings, datetime.now(UTC) - timedelta(days=400))
    add_reviewed_run(settings, datetime.now(UTC) - timedelta(days=100), FIRST_CLAIM)
    before = everything(settings)
    assert purge_next_requests.main(["--dry-run"]) == 0
    shown = capsys.readouterr().out
    assert "nothing changed" in shown and str(settings.database_path) in shown
    assert "reasons: 1\nRun rows: 1" in shown
    assert everything(settings) == before
    assert purge_next_requests.main([]) == 0
    assert "Cleaned" in capsys.readouterr().out
    [left] = rows(settings, "next_request_runs")
    assert left["note_text"] is None


@pytest.mark.parametrize("argument", ["--dry", "--force", "now"])
def test_the_command_rejects_other_arguments(settings, monkeypatch, argument):
    monkeypatch.setenv("LOSS_DESK_DB", str(settings.database_path))
    add_reviewed_run(settings, datetime.now(UTC) - timedelta(days=400))
    with pytest.raises(SystemExit) as stopped:
        purge_next_requests.main([argument])
    assert stopped.value.code == 2 and len(rows(settings, "next_request_runs")) == 1


def test_the_command_fails_without_a_database(tmp_path, monkeypatch, capsys):
    path = tmp_path / "typo" / "none.db"
    monkeypatch.setenv("LOSS_DESK_DB", str(path))
    assert purge_next_requests.main([]) == 1
    assert "Cleanup failed" in capsys.readouterr().out and not path.parent.exists()


# Storage ------------------------------------------------------------------------------------


MARKERS = ["current", "missing", "different"]


def older_database(settings, marker: str) -> dict[str, list[dict]]:
    """A database from before NR-05 with changed data and the given seed marker."""
    with transaction(settings.database_path) as connection:
        connection.execute("DROP TABLE next_request_runs")
        connection.execute("DROP TABLE next_request_cost_ledger")
        connection.execute("UPDATE claims SET summary = 'kept claim'")
        connection.execute("UPDATE evidence SET body = 'kept evidence'")
        record_audit(
            connection, actor_id=FIRST_ADJUSTER, action="test.kept", entity_type="claim",
            entity_id=DRIVER_CLAIM, details={},
        )  # fmt: skip
        if marker == "missing":
            connection.execute("DELETE FROM app_meta")
        elif marker == "different":
            connection.execute("UPDATE app_meta SET value = '2020-01-01.1'")
    return everything(settings)


@pytest.mark.parametrize("marker", MARKERS)
def test_the_schema_upgrade_keeps_all_data(settings, monkeypatch, capsys, marker):
    before = older_database(settings, marker)
    monkeypatch.setenv("LOSS_DESK_DB", str(settings.database_path))
    assert upgrade_schema.main() == 0
    shown = capsys.readouterr().out
    assert ("LOSS_DESK_SEED=0" in shown) is (marker != "current")
    after = everything(settings)
    assert after["next_request_runs"] == after["next_request_cost_ledger"] == []
    assert {name: after[name] for name in before} == before
    # The start that the command names as safe keeps the data, the ledger included.
    store.charge_attempt(settings.database_path, begin(settings, now=datetime.now(UTC)))
    before = everything(settings)
    with TestClient(create_app(replace(settings, seed_on_start=marker == "current"))):
        pass
    assert everything(settings) == before
    assert upgrade_schema.main() == 0  # and it can be repeated
    assert everything(settings) == before


@pytest.mark.parametrize("marker", ["missing", "different"])
def test_the_warning_is_true_an_ordinary_start_replaces_the_data(settings, marker):
    """Existing seeding behaviour, unchanged by NR-05: why the upgrade never seeds."""
    older_database(settings, marker)
    with TestClient(create_app(settings)):
        pass
    after = everything(settings)
    assert not [row for row in after["claims"] if row["summary"] == "kept claim"]
    assert not [row for row in after["audit_log"] if row["action"] == "test.kept"]


def test_the_schema_upgrade_refuses_an_outdated_table(settings, monkeypatch, capsys):
    older_database(settings, "missing")
    with transaction(settings.database_path) as connection:
        connection.execute("ALTER TABLE actors DROP COLUMN kind")
    before = everything(settings)
    monkeypatch.setenv("LOSS_DESK_DB", str(settings.database_path))
    assert upgrade_schema.main() == 1
    assert "Outdated tables: actors. No change." in capsys.readouterr().out
    assert everything(settings) == before


def test_the_schema_upgrade_never_creates_a_database(tmp_path, monkeypatch, capsys):
    path = tmp_path / "typo" / "none.db"
    monkeypatch.setenv("LOSS_DESK_DB", str(path))
    assert upgrade_schema.main() == 1
    assert "Nothing was created" in capsys.readouterr().out and not path.parent.exists()


def test_a_reset_clears_runs_and_ledger_with_the_claims(settings):
    add_reviewed_run(settings, NOW)
    assert TABLES_IN_DELETE_ORDER.index("next_request_runs") < TABLES_IN_DELETE_ORDER.index(
        "claims"
    )
    seed_database(settings.database_path, force=True)
    assert rows(settings, "next_request_runs") == rows(settings, "next_request_cost_ledger") == []


def test_runs_are_not_part_of_the_claim_record_or_api(app, client):
    settings = replace(
        app.state.settings, bedrock_input_usd_per_1k=0.00006, bedrock_output_usd_per_1k=0.00024
    )
    url = f"/api/claims/{DRIVER_CLAIM}"
    client.post("/session", data={"actor_id": "maya.chen"})
    before = client.get(url).json()
    run = add_reviewed_run(settings, NOW)
    assert client.get(url).json() == before
    page = client.get(f"/claims/{DRIVER_CLAIM}").text
    assert run.run_id not in page and NOTE not in page and REASON not in page
