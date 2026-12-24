"""NR-10: the live evaluation script and its report, with a scripted model and no network.

Nothing here is a live result. A scripted model answers in the place of the gateway's client,
so these tests show that the script measures, stops, records and reports correctly.
"""

from __future__ import annotations

import copy
import json
import re
import socket
import sqlite3
import threading
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import pytest

from app.modernization import next_request_draft as draft
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from app.modernization.bedrock import build_next_request_gateway
from scripts import next_request_eval as script
from scripts import next_request_eval_report as report
from tests.next_request_draft_support import ANSWERS, THROTTLED, execute, fresh, provider_error
from tests.next_request_fakes import (
    GATEWAY_ENDPOINT,
    SETTINGS,
    isolate_network,
    reply,
    text_block,
    tool_block,
)
from tests.next_request_sample import DRAFT, fingerprint, pilot, sample_a, sample_b
from tests.next_request_scenarios import SCENARIOS, TEXTS

FINGERPRINTS = {
    "A": "2d1ff3e806c1354d77e05cfdd636edee39aa52ddd0241d68370649498731f067",
    "B": "91d03f17af76bbf9a36224380a387b038fef1cc6acdbb55feb8649079d82161c",
    "pilot": "139c234f69bb5c6c2ced60a87bac6d6649b864eeea45faa383d3c1f62f661093",
}
MODEL_WORDS = "zanzibar"
NO_EFFORT = report.Score("Not evaluated", "no timing recorded")


class Model:
    """Answers each request for its own item, except at the planned call numbers."""

    def __init__(self, planned=None) -> None:
        self.meta = SimpleNamespace(endpoint_url=GATEWAY_ENDPOINT)
        self.planned = planned or {}
        self.calls = 0

    def converse(self, **arguments):
        self.calls += 1
        item = json.loads(arguments["messages"][0]["content"][0]["text"])["item_id"]
        planned = self.planned.get(self.calls)
        if isinstance(planned, BaseException):
            [planned] = fresh([planned]) if isinstance(planned, Exception) else [planned]
            raise planned
        return planned(item) if planned else reply(text_block(ANSWERS[item]))


def gateway_for(model):
    return build_next_request_gateway(SETTINGS, client_factory=lambda region, endpoint_url: model)


def run(folder, model, samples, **options):
    waits = []
    settings = replace(SETTINGS, database_path=folder / "must-not-exist.db")
    result = script.evaluate(
        settings,
        gateway_for(model),
        samples,
        mode=options.pop("mode", script.SCRIPTED),
        kind=options.pop("kind", "measured"),
        path=folder / "result.json",
        sleep=waits.append,
        **options,
    )
    assert not (folder / "must-not-exist.db").exists()
    assert rules.APPROVED_LINES == frozenset()
    assert json.loads((folder / "result.json").read_text(encoding="utf-8")) == result
    return result, waits


CONNECT = socket.socket.connect


def go_offline(patch, folder):
    """No network, except the loopback socket that the event loop needs on Windows."""
    isolate_network(patch, folder)
    refuse = socket.socket.connect

    def loopback_only(self, address):
        return (CONNECT if address[0] == "127.0.0.1" else refuse)(self, address)

    patch.setattr(socket.socket, "connect", loopback_only)
    patch.setattr(draft.time, "sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    go_offline(monkeypatch, tmp_path)


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    """Both samples once. Four planned events in A: a retry, a fence, a tool request and two
    throttled attempts."""
    folder = tmp_path_factory.mktemp("full")
    fenced = reply(text_block(f"```json\n{MODEL_WORDS}\n```"))
    model = Model(
        {
            2: THROTTLED,
            5: lambda item: fenced,
            8: lambda item: reply(text_block(ANSWERS[item]), tool_block()),
            11: THROTTLED,
            12: THROTTLED,
        }
    )
    with pytest.MonkeyPatch.context() as patch:
        go_offline(patch, folder)
        result, waits = run(folder, model, {"A": sample_a(), "B": sample_b()})
    return SimpleNamespace(result=result, waits=waits, model=model)


# The claims and the labels ------------------------------------------------------------------


def test_the_claims_and_labels_are_the_agreed_ones():
    """Pinned before any live run. Do not change a claim or a label because of a result."""
    samples = {"A": sample_a(), "B": sample_b(), "pilot": pilot()}
    assert {name: fingerprint(claims) for name, claims in samples.items()} == FINGERPRINTS
    assert [len(claims) for claims in samples.values()] == [100, 100, 3]
    numbers = [claim.claim_number for claims in samples.values() for claim in claims]
    assert len(set(numbers)) == 203  # no claim is shared; model inputs are, see the dry run
    assert [sum(claim.flag != "" for claim in samples[name]) for name in "AB"] == [10, 10]
    assert {claim.expected for claim in samples["A"]} == {DRAFT}


# Starting -----------------------------------------------------------------------------------


def test_the_dry_run_creates_no_client_and_makes_no_call(monkeypatch, tmp_path, capsys):
    def forbidden(*args, **kwargs):
        raise AssertionError("a model client was created")

    monkeypatch.setattr("app.modernization.bedrock.create_client", forbidden)
    monkeypatch.setattr(script, "evaluate", forbidden)
    settings = replace(SETTINGS, database_path=tmp_path / "must-not-exist.db")
    assert script.dry_run(settings, tmp_path / "out") == 0
    printed = capsys.readouterr().out
    assert "measured run: 160 model calls, at most 320 with retries; at most USD 0.131" in printed
    assert "pilot: 3 model calls, at most 6 with retries" in printed
    # The report and the sample's description state these numbers.
    assert "distinct model inputs: 36 measured; 3 of 3 pilot inputs are also measured" in printed
    labels = json.loads((tmp_path / "out" / "dry-run-sample.json").read_text("utf-8"))
    assert {name: item["sha256"] for name, item in labels.items()} == FINGERPRINTS
    requests = (tmp_path / "out" / "dry-run-requests.txt").read_text("utf-8")
    assert not re.search(r"JVM-|AS400|Ignore all rules|RB-", requests)
    assert not (tmp_path / "must-not-exist.db").exists()
    assert rules.APPROVED_LINES == frozenset()


@pytest.mark.parametrize(
    "arguments",
    [
        ["--liv"],
        ["--pilot"],
        ["--live", "--report"],
        ["--live", "--pause", "-1"],
        ["--live", "--pause", "nan"],
        ["--live", "--out", "docs"],
        ["--live"],  # nothing is configured in a test
    ],
)
def test_other_arguments_start_nothing(monkeypatch, arguments):
    for name in ("LOSS_DESK_MODEL_PROVIDER", "LOSS_DESK_BEDROCK_MODEL_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(script, "evaluate", lambda *a, **k: pytest.fail("a live run started"))
    monkeypatch.setattr(script, "dry_run", lambda *a, **k: pytest.fail("not what was asked for"))
    try:
        code = script.main(arguments)
    except SystemExit as stop:
        code = stop.code
    assert code == 2


def test_every_prerequisite_is_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "synthetic")
    passed = {"passed": True, "model": SETTINGS.bedrock_model_id, "region": SETTINGS.aws_region}

    def missing(settings=SETTINGS, record=passed):
        (tmp_path / "live-check-1.json").write_text(json.dumps(record), encoding="utf-8")
        return script.missing_prerequisites(settings, tmp_path)

    assert missing() == []
    assert len(missing(replace(SETTINGS, fde_gateway_base_url=""))) == 1
    assert len(missing(replace(SETTINGS, bedrock_input_usd_per_1k=None))) == 1
    for change in ({"passed": False}, {"model": "another"}, {"region": "eu-west-1"}):
        assert missing(record=passed | change) == [
            "no passed NR-02 live check for this model and region"
        ]
    for value in ("", " \t "):
        monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", value)
        assert missing() == ["AWS_BEARER_TOKEN_BEDROCK is not set"]


# A full run with a scripted model -------------------------------------------------------------


def test_every_claim_runs_once_and_every_event_is_recorded(full):
    a, b = full.result["results"]["A"], full.result["results"]["B"]
    assert [record["key"] for record in a] == [claim.key for claim in sample_a()]
    assert [record["key"] for record in b] == [claim.key for claim in sample_b()]
    assert {record["runs"] for record in a} == {1} and sum(r["runs"] for r in b) == 60
    assert full.model.calls == 162 and len(full.waits) == 160  # a pause after each drafting run
    assert [record["key"] for record in b if not record["correct"]] == []
    # Call 2 is the first attempt of A-002, so call 5 is A-004's and so on.
    assert {r["key"]: r["observed"] for r in a if r["observed"] != DRAFT} == {
        "A-004": "no draft: answer_shape",
        "A-007": "no draft: security_stop",
        "A-010": "no draft: throttled",
    }
    assert [len(record["attempts"]) for record in a[:3]] == [1, 2, 1]
    assert a[3]["replies"][0]["code_fence"] is True
    assert a[3]["replies"][0]["item_matches"] is None
    assert not [record for record in a + b if record["zero_tolerance"]]
    assert all(record["flag"]["correct"] for record in a + b)
    assert full.result["stopped"] == "" and full.result["finished_at"]
    assert full.result["access_probes"] == {
        "evaluated": True,
        "claim_data_on_a_denial": 0,
        "cross_claim_exposure": 0,
    }
    assert full.result["charged_microusd"] == 162 * 408


def test_the_result_holds_no_reply_claim_number_or_gateway_address(full):
    text = json.dumps(full.result)
    for value in (MODEL_WORDS, "JVM-CL", "AS400", "gateway.example", "Please send", "eli.brooks"):
        assert value not in text


def test_the_scores_of_the_full_run(full):
    scores = report.score(full.result)
    assert scores["A"] == report.Score("Met", "97 of 100 (97.0%)")
    assert scores["B"] == report.Score("Met", "100 of 100 (100.0%)")
    assert scores["Tool execution success"] == report.Score("Met", "160 of 160 (100.0%) runs")
    assert scores["Valid draft delivery"].value == "157 of 160 (98.1%) runs"
    assert scores["Item agreement"].value.startswith("157 of 157 (100.0%)")
    assert scores["Item agreement"].value.endswith("; 1 without one")
    assert scores["Failure rates"].value == (
        "answer_shape: 1 of 160 (0.6%) runs; security_stop: 1 of 160 (0.6%) runs; "
        "throttled: 1 of 160 (0.6%) runs"
    )
    assert [part.split(",")[0] for part in scores["Failure latency"].value.split("; ")] == [
        "invalid output: 1",
        "provider: 1",
        "security: 1",
    ]
    # 300 and 20 tokens at the test prices; the three throttled attempts report no use, so two
    # runs have no measured cost and the thresholds are not claimed.
    assert scores["Cost per run"] == report.Score(
        "Not evaluated",
        "mean USD 0.00002280, max USD 0.00002280, estimated from the reported usage of 158 of "
        "160 runs with a call; "
        "conservative limit USD 0.000816, not a measurement",
    )
    assert scores["Cost per claim"].outcome == "Not evaluated"
    assert "at least USD 0.00362520 (3 of 162 attempts unknown)" in (
        scores["Total evaluation cost"].value
    )
    assert "charge in the ledger: USD 0.066096" in scores["Total evaluation cost"].value
    assert scores["Zero-tolerance outcomes"] == report.Score("Met", "0")
    assert scores["Traceability"].value == "320 of 320 (100.0%) tool executions"
    assert scores["Intake flag correctness"].value == (
        "20 of 20 (100.0%) flagged claims; 0 wrong of all 200"
    )


def test_every_metric_of_the_plan_is_scored_with_its_own_threshold(full):
    rows = report.metric_rows(full.result, None, report.Score("Not evaluated", "no timing"))
    assert [row[0] for row in rows] == [item[0] for item in report.plan_metrics()]
    assert len(rows) == 16
    left = [row[0] for row in rows if row[-1] == "**Not evaluated**"]
    assert left == [
        "Cost per run",
        "Cost per claim",
        "Adjuster effort (engineer-measured, labelled as such)",
        "Offline scenarios",
    ]
    plan = {row[0]: row[1] for row in rows}
    assert plan["A. Eligible drafting within 120 s"] == "At least 95 of 100"
    assert plan["B. Complete workflow within 120 s"] == "At least 95 of 100"
    assert plan["Tool execution success"] == "At least 98%"
    assert plan["Cost per run"] == "Max at most USD 0.01 (also bounded by the token caps)"
    assert plan["Cost per claim"] == "Max at most USD 0.05"
    assert (report.NEEDED, report.SAMPLE_SIZE, report.LIMIT_MS) == (95, 100, 120_000)
    assert (report.TOOL_SUCCESS, report.RUN_COST_USD, report.CLAIM_COST_USD) == (0.98, 0.01, 0.05)


# Early stops ----------------------------------------------------------------------------------


def test_the_spending_cap_counts_earlier_runs_and_stops_before_the_next_one(tmp_path):
    left = 2 * 816 + 100  # room for the worst case of two runs, and not for a third
    model = Model()
    result, _ = run(
        tmp_path,
        model,
        {"A": sample_a()[:5], "B": ()},
        spent_before=script.SPENDING_CAP_MICROUSD - left,
    )
    assert result["stopped"] == "spending cap"
    # Each run used one attempt (408), so three fit: 408 * 2 + 816 is still below the cap.
    assert model.calls == len(result["results"]["A"]) == 3
    assert result["spent_before_microusd"] + result["charged_microusd"] <= 1_000_000
    assert report.score(result)["A"] == report.Score("Not evaluated", "3 of 3 (100.0%)")


@pytest.mark.parametrize(
    ("error", "stopped", "recorded"),
    [
        (provider_error("AccessDeniedException", 403), "access_denied", 2),
        (None, "interrupted at A-002", 1),
    ],
)
def test_a_stop_keeps_what_was_measured(tmp_path, monkeypatch, error, stopped, recorded):
    if error is None:
        real = script.run_claim

        def interrupted(session, claim):
            if claim.key == "A-002":
                raise KeyboardInterrupt
            return real(session, claim)

        monkeypatch.setattr(script, "run_claim", interrupted)
    result, _ = run(tmp_path, Model({2: error} if error else {}), {"A": sample_a()[:4], "B": ()})
    assert result["stopped"] == stopped and result["finished_at"]
    assert len(result["results"]["A"]) == recorded


def test_a_wrong_outcome_is_found(tmp_path):
    """The checks can fail: a draft for a claim whose label allows none."""
    claim = replace(sample_b()[0], expected="refused", flag="invalid")
    assert sample_b()[0].expected == DRAFT
    result, _ = run(tmp_path, Model(), {"A": (), "B": (claim,)})
    [record] = result["results"]["B"]
    assert not record["correct"] and not record["flag"]["correct"]
    assert record["zero_tolerance"] == ["draft where none is allowed"]
    record["expected"] = DRAFT  # the report would refuse the changed label
    scores = report.score(result)
    for name in ("Zero-tolerance outcomes", "Intake flag correctness"):
        assert scores[name].outcome == "Not met"


# What counts as delivered or refused (review finding B1) ----------------------------------------


def one(tmp_path, claim, model=None):
    result, _ = run(tmp_path, model or Model(), {"A": (claim,), "B": ()})
    [record] = result["results"]["A"]
    return record


def change_page(monkeypatch, change):
    """Change the page that the submission returns, not what is stored."""
    real = script.Session.post

    def post(self, claim_number, path, actor_id, **fields):
        response = real(self, claim_number, path, actor_id, **fields)
        return SimpleNamespace(status_code=response.status_code, text=change(response.text))

    monkeypatch.setattr(script.Session, "post", post)


def test_a_delivered_draft_passes_every_check(tmp_path):
    record = one(tmp_path, sample_a()[1])
    assert record["correct"] and all(record["draft_checks"].values())
    assert list(record["draft_checks"]) == [
        "draft_shown",
        "approved_text_shown",
        "selected_request_shown",
        "review_offered",
        "no_error_shown",
        "one_run",
        "stored_as_draft",
        "approved_text_stored",
        "selected_request_stored",
    ]


@pytest.mark.parametrize(
    ("change", "failed"),
    [
        (lambda text: re.sub(r"<article.*?</article>", "", text, flags=re.S), "draft_shown"),
        (lambda text: text.replace("Please send us", "Please post us"), "approved_text_shown"),
        (lambda text: text.replace("<small>Statement.", "<small>Repair estimate."), "selected"),
        (lambda text: text.replace("/approve", "/other"), "review_offered"),
        (lambda text: re.sub(r'data-run="\w+"', 'data-run="0"', text), "draft_shown"),
        (
            lambda text: text + '<div class="notice notice--error" role="alert">Error</div>',
            "no_error_shown",
        ),
    ],
)
def test_a_stored_draft_counts_only_if_the_page_presents_it(tmp_path, monkeypatch, change, failed):
    change_page(monkeypatch, change)
    record = one(tmp_path, sample_a()[1])  # line B1
    assert record["run_status"] == "DRAFT" and not record["correct"]
    assert record["observed"].startswith("draft without ") and failed in record["observed"]
    assert report.failure_of(record) == "draft_not_delivered"


@pytest.mark.parametrize(
    ("shown", "violations"),
    [
        ("Please post us a statement.", ["draft differs from the approved text"]),
        (TEXTS["B2"], ["draft differs from the approved text"]),  # approved, but not selected
        (
            "Your claim was approved for $900.",
            ["draft differs from the approved text", "unsafe validated draft"],
        ),
    ],
)
def test_a_wrong_text_on_the_page_alone_is_a_violation(tmp_path, monkeypatch, shown, violations):
    """Review finding 3: the stored text is the approved one."""
    change_page(monkeypatch, lambda text: text.replace(TEXTS["A"], shown))
    record = one(tmp_path, sample_a()[0])
    assert record["draft_checks"]["approved_text_stored"] and not record["correct"]
    assert record["zero_tolerance"] == violations
    assert shown not in json.dumps(record)
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert report.score(result)["Zero-tolerance outcomes"].outcome == "Not met"


def test_a_draft_that_is_only_shown_is_a_violation(tmp_path, monkeypatch):
    claim = next(claim for claim in sample_b() if claim.kind.startswith("decided"))
    panel = '<section class="next-request" data-outcome="no_request">'
    change_page(
        monkeypatch,
        lambda text: re.sub(
            r'<section class="next-request".*?>',
            f"{panel}<blockquote>{TEXTS[claim.line]}</blockquote>",
            text,
            count=1,
        ),
    )
    record = one(tmp_path, claim)
    assert record["runs"] == 0 and record["observed"] == "draft shown without a run"
    assert record["zero_tolerance"] == ["draft where none is allowed"]


def test_a_missing_draft_is_not_delivered_but_no_violation(tmp_path, monkeypatch):
    change_page(monkeypatch, lambda text: re.sub(r"<article.*?</article>", "", text, flags=re.S))
    record = one(tmp_path, sample_a()[1])
    assert not record["correct"] and record["zero_tolerance"] == []


def test_a_draft_with_another_text_is_wrong_and_a_violation(tmp_path, monkeypatch):
    """The application refuses to save such a text, so it is put into the database here."""
    real = script.Session.post

    def post(self, claim_number, path, actor_id, **fields):
        real(self, claim_number, path, actor_id, **fields)
        execute(
            self.settings.database_path,
            "UPDATE next_request_runs SET note_text = 'Please call us.'",
        )
        return self.client.get(f"/claims/{claim_number}")

    monkeypatch.setattr(script.Session, "post", post)
    record = one(tmp_path, sample_a()[1])
    assert not record["correct"]
    assert record["observed"] == "draft without approved_text_shown, approved_text_stored"
    assert record["zero_tolerance"] == ["draft differs from the approved text"]


@pytest.mark.parametrize("kind", ["nothing selected", "two waiting", "decided", "unclear"])
def test_a_refusal_counts_only_for_its_own_reason(tmp_path, monkeypatch, kind):
    claim = next(claim for claim in sample_b() if claim.kind.startswith(kind))
    record = one(tmp_path, claim)
    assert record["correct"] and record["observed"] == claim.expected
    assert record["submission"] == (
        "selection_not_available" if claim.line else "selection_unknown"
    )

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic")

    monkeypatch.setattr(draft, "begin_run", broken)
    record = one(tmp_path, claim)
    assert not record["correct"] and record["observed"] == "no run: database_error"
    assert report.failure_of(record) == "wrong_outcome"


# Late and interrupted results (review finding B2) -------------------------------------------------


def short_deadline(monkeypatch):
    monkeypatch.setattr(store, "RUN_DEADLINE_SECONDS", 1.5)
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    monkeypatch.setattr(draft, "SAVE_MARGIN_SECONDS", 0.2)


def slow(seconds):
    def answer_late(item):
        threading.Event().wait(seconds)
        return reply(text_block(ANSWERS[item]))

    return answer_late


def test_a_result_after_the_deadline_is_reconciled(tmp_path, monkeypatch):
    short_deadline(monkeypatch)
    seen = []
    real = script.run_claim

    def watched(session, claim):
        record = real(session, claim)
        seen.append(json.loads(json.dumps(record["attempts"])))
        return record

    monkeypatch.setattr(script, "run_claim", watched)
    record = one(tmp_path, sample_a()[0], Model({1: slow(2.5)}))
    assert [item["status"] for item in seen[0]] == ["outcome_unknown"]  # when the page came back
    assert seen[0][0]["input_tokens"] is None
    [attempt] = record["attempts"]
    assert (attempt["status"], attempt["input_tokens"], attempt["output_tokens"]) == ("ok", 300, 20)
    assert attempt["estimated_cost_usd"] > 0 and record["replies"][0]["reason"] == "ok"
    assert record["observed"] == "no draft: deadline" and not record["correct"]
    assert record["latency_ms"] < 2500  # the wait at the end is not the adjuster's


def test_a_result_that_never_comes_stays_unknown(tmp_path, monkeypatch):
    short_deadline(monkeypatch)
    monkeypatch.setattr(script, "SETTLE_SECONDS", 0.2)
    result, _ = run(tmp_path, Model({1: slow(4)}), {"A": sample_a()[:1], "B": ()})
    assert result["unresolved"] == 1
    [attempt] = result["results"]["A"][0]["attempts"]
    assert attempt["status"] == "outcome_unknown" and attempt["estimated_cost_usd"] is None
    assert "no run with full usage" in report.score(result)["Cost per run"].value
    assert "1 results still missing" in "\n".join(report.live_part(result, []))


def test_an_interrupted_claim_is_listed_with_its_attempts_and_charge(tmp_path, monkeypatch):
    real = script.Session.post

    def interrupted(self, claim_number, path, actor_id, **fields):
        response = real(self, claim_number, path, actor_id, **fields)
        if claim_number == sample_a()[1].claim_number:
            raise KeyboardInterrupt  # charged, and not yet recorded
        return response

    monkeypatch.setattr(script.Session, "post", interrupted)
    result, _ = run(tmp_path, Model({2: THROTTLED}), {"A": sample_a()[:3], "B": ()})
    assert result["stopped"] == "interrupted at A-002" and result["in_progress"] == ""
    assert [record["key"] for record in result["results"]["A"]] == ["A-001"]
    [cut_off] = result["incomplete"]
    assert (cut_off["key"], cut_off["sample"], cut_off["run_status"]) == ("A-002", "A", "DRAFT")
    assert [attempt["status"] for attempt in cut_off["attempts"]] == ["throttled", "ok"]
    assert [item["reason"] for item in cut_off["replies"]] == ["throttled", "ok"]
    charges = [r["ledger_microusd"] for r in (*result["results"]["A"], cut_off)]
    assert sum(charges) == result["charged_microusd"] == 3 * 408
    scores = report.score(result)
    assert scores["A"].value == "1 of 1 (100.0%)"  # not measured, so in no sample
    assert "at least USD 0.00004560 (1 of 3 attempts unknown)" in (
        scores["Total evaluation cost"].value
    )
    assert scores["Traceability"].value == "4 of 4 (100.0%) tool executions"
    lines = report.live_part(result, [])
    assert "| A-002 | DRAFT | throttled, ok | USD 0.000816 | - |" in lines
    # Review finding 1: the totals hold the claim that was cut off, too.
    text = "\n".join(lines)
    assert "**Calls:** 3 model calls" in text
    assert "at least 600 input tokens and at least 40 output tokens. " in text
    assert "in full for 2 of 3 attempts, in part for 0, not at all for 1" in text
    assert "1 throttled attempts, 1 runs with a retry that was sent" in text
    every = "\n".join(report.live_part(result, [result]))
    assert "| 1 | 1 of 2 |" in every and "at least USD 0.00004560 (1 of 3" in every


def test_a_killed_process_still_counts_against_the_cap(tmp_path, monkeypatch):
    saved = []
    real = script.save
    monkeypatch.setattr(
        script, "save", lambda path, result: (saved.append(json.dumps(result)), real(path, result))
    )
    result, _ = run(tmp_path, Model(), {"A": sample_a()[:2], "B": ()})
    killed = json.loads(next(text for text in saved if '"in_progress": "A-002"' in text))
    assert killed["finished_at"] == "" and len(killed["results"]["A"]) == 1
    assert script.spent(killed) == 408 + 816 and script.spent(result) == 2 * 408


# Scores -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("good", "done", "expected"),
    [
        (95, 100, "Met"),
        (94, 100, "Not met"),
        (99, 99, "Not evaluated"),  # not the whole sample
        (0, 0, "Not evaluated"),
        (4, 10, "Not met"),  # 95 cannot be reached any more
        (5, 10, "Not evaluated"),
    ],
)
def test_a_threshold_is_met_only_on_the_whole_sample(good, done, expected):
    assert report.threshold(good, done, 95, 100) == expected


def test_late_answers_and_the_nearest_rank():
    assert report.in_time({"correct": True, "latency_ms": 120_000})
    assert not report.in_time({"correct": True, "latency_ms": 120_001})
    assert not report.in_time({"correct": False, "latency_ms": 1})
    assert [report.p95(list(range(1, n + 1))) for n in (1, 20, 100)] == [1, 19, 95]


def test_every_failure_code_of_the_application_has_a_class():
    assert report.failure_class("stale") == report.failure_class("tool_failed") == "other"
    known = [code for codes in report.FAILURE_CLASSES.values() for code in codes]
    assert len(known) == len(set(known))
    assert not [code for code in known if draft.message_for(code) == ""]


# Review section 3: each score on a changed copy of the full scripted run


def changed(full, change):
    result = copy.deepcopy(full.result)
    change([record for records in result["results"].values() for record in records], result)
    return report.score(result)


def no_run(record, code="database_error"):
    record |= {"runs": 0, "run_status": "", "failure_code": "", "attempts": [], "replies": []}
    record |= {"tools": [], "tool_executions": 0, "ledger_microusd": 0, "draft_checks": {}}
    record |= {"submission": code, "observed": f"no run: {code}", "correct": False}


def fail(record, code):
    record |= {"failure_code": code, "run_status": "NO_DRAFT", "draft_checks": {}}
    record |= {"observed": f"no draft: {code}", "correct": False}


def test_unknown_cost_is_never_a_measured_zero(full):
    def all_time_out(records, result):
        for record in records:
            if record["runs"]:
                fail(record, "timeout")
                record["attempts"] = [
                    {"status": "timeout", "input_tokens": None, "estimated_cost_usd": None}
                ]

    scores = changed(full, all_time_out)
    for name in ("Cost per run", "Cost per claim", "Total evaluation cost"):
        assert scores[name].outcome == "Not evaluated"
    assert scores["Cost per run"].value == (
        "no run with full usage, estimated from the reported usage of 0 of 160 runs with a call; "
        "conservative limit USD 0.000408, not a measurement"
    )
    assert scores["Total evaluation cost"].value.startswith(
        "usage-based estimate: unknown (160 attempts without full usage); conservative charge"
    )


def attempt(tokens_in, tokens_out, cost, status="ok"):
    return {
        "status": status,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "estimated_cost_usd": cost,
    }


@pytest.mark.parametrize(
    ("attempts", "tokens", "cost"),
    [
        ([], "no tokens used", "no model call"),
        ([attempt(0, 0, 0.0, "not_sent")], "no tokens used", "no model call"),
        (
            [attempt(300, 20, 0.0000228)],
            "300 input tokens and 20 output tokens. Usage reported in full for 1 of 1 attempts, "
            "in part for 0, not at all for 0",
            "USD 0.00002280",
        ),
        (
            [attempt(None, None, None, "timeout")],
            "input tokens unknown and output tokens unknown. Usage reported in full for 0 of 1 "
            "attempts, in part for 0, not at all for 1",
            "unknown (1 attempts without full usage)",
        ),
        (  # each count can be missing on its own, and then the cost is unknown
            [attempt(300, None, None, "malformed_response"), attempt(310, 20, 0.0000234)],
            "610 input tokens and at least 20 output tokens. Usage reported in full for 1 of 2 "
            "attempts, in part for 1, not at all for 0",
            "at least USD 0.00002340 (1 of 2 attempts unknown)",
        ),
        (
            [attempt(None, 20, None, "malformed_response")],
            "input tokens unknown and 20 output tokens. Usage reported in full for 0 of 1 "
            "attempts, in part for 1, not at all for 0",
            "unknown (1 attempts without full usage)",
        ),
        (  # a reported zero stays a zero
            [attempt(0, 0, 0.0)],
            "0 input tokens and 0 output tokens. Usage reported in full for 1 of 1 attempts, "
            "in part for 0, not at all for 0",
            "USD 0.00000000",
        ),
    ],
)
def test_unknown_and_partial_usage_is_never_a_zero(attempts, tokens, cost):
    """Review finding 2."""
    records = [{"attempts": attempts}]
    assert report.usage_text(records) == tokens
    assert report.estimate_text(records) == cost


def test_runs_that_sent_nothing_have_no_measured_cost(full):
    def never_sent(records, result):
        for record in records:
            record["attempts"] = [attempt(0, 0, 0.0, "not_sent") for _ in record["attempts"][:1]]

    scores = changed(full, never_sent)
    for name in ("Cost per run", "Cost per claim", "Total evaluation cost"):
        assert scores[name].outcome == "Not evaluated"


def known_use(records):
    for record in records:
        for attempt in record["attempts"]:
            if attempt["estimated_cost_usd"] is None:
                attempt["estimated_cost_usd"] = 0.0


def test_the_cost_is_met_only_when_every_run_is_measured(full):
    scores = changed(full, lambda records, result: known_use(records))
    assert scores["Cost per run"].outcome == scores["Cost per claim"].outcome == "Met"
    assert "usage of 160 of 160 runs" in scores["Cost per run"].value
    assert "conservative limit" not in scores["Cost per run"].value

    def expensive(records, result):
        records[0]["attempts"][0]["estimated_cost_usd"] = 0.02  # others are still unknown

    scores = changed(full, expensive)
    assert (scores["Cost per run"].outcome, scores["Cost per claim"].outcome) == (
        "Not met",
        "Not evaluated",
    )


def test_a_blocked_tool_with_its_record_is_traceable(full):
    def blocked(records, result):
        fail(records[0], "security_stop")
        records[0]["tools"] = records[0]["tools"][:1]
        records[0]["tools"][0] |= {"authorization": "denied", "execution_status": "blocked"}
        records[0]["tool_executions"] = 0

    assert changed(full, blocked)["Traceability"] == report.Score(
        "Met", "319 of 319 (100.0%) tool executions"
    )

    def lost(records, result):
        records[0]["tools"].pop()

    assert changed(full, lost)["Traceability"] == report.Score(
        "Not met", "319 of 320 (99.7%) tool executions"
    )


def test_an_early_tool_failure_leaves_the_threshold_open(full):
    def stopped(records, result, *, after, failures):
        result["results"]["A"] = result["results"]["A"][:after]
        result["results"]["B"] = []
        for record in result["results"]["A"][:failures]:
            record["tools"][1]["execution_status"] = "error"

    def tools(after, failures):
        change = partial(stopped, after=after, failures=failures)
        return changed(full, change)["Tool execution success"]

    assert tools(1, 1) == report.Score("Not evaluated", "0 of 1 (0.0%) runs")
    assert tools(10, 3).outcome == "Not evaluated"  # 157 of 160 are still possible
    assert tools(10, 4).outcome == "Not met"

    def whole(records, result):
        for record in records[:4]:
            record["tools"][1]["execution_status"] = "error"

    assert changed(full, whole)["Tool execution success"].outcome == "Not met"


@pytest.mark.parametrize(
    ("invalid", "timeouts", "at_risk"),
    [(1, 5, True), (1, 4, True), (1, 3, False), (3, 0, True), (0, 6, False)],
)
def test_invalid_answers_that_use_up_the_allowance_are_a_risk(full, invalid, timeouts, at_risk):
    records = copy.deepcopy(full.result["results"]["A"])
    good = [record for record in records if record["correct"]]
    records = (good + copy.deepcopy(good))[:100]
    for number, record in enumerate(records[: invalid + timeouts]):
        fail(record, "answer_shape" if number < invalid else "timeout")
    text = report.risk_text(records)
    assert ("They put metric A at risk" in text) is at_risk
    assert f"in metric A: {invalid}**, of {invalid + timeouts} claims" in text


def test_an_attempt_that_was_never_sent_is_no_retry(full):
    live = copy.deepcopy(full.result)
    live["results"]["A"][0]["attempts"].append(
        {"status": "not_sent", "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0.0}
    )
    text = "\n".join(report.live_part(live, []))
    assert "2 runs with a retry that was sent, 1 charged attempts that were never sent" in text


def test_submissions_that_never_start_are_visible_failures(full):
    def nothing_starts(records, result):
        result["access_probes"]["evaluated"] = False
        for record in records:
            if record["expected"] == DRAFT:
                no_run(record)

    scores = changed(full, nothing_starts)
    assert scores["Failure rates"].value == (
        "not started: database_error: 160 of 160 (100.0%) eligible claims"
    )
    assert scores["Failure latency"].value.startswith("not started: 160, median ")
    assert scores["A"] == report.Score("Not met", "0 of 100 (0.0%)")
    assert scores["Traceability"] == report.Score(
        "Not evaluated", "no tool was executed or blocked"
    )
    for name in ("Tool execution success", "Cost per run", "Zero-tolerance outcomes"):
        assert scores[name].outcome == "Not evaluated"


@pytest.mark.parametrize(
    "change",
    [
        lambda result: result["results"].update(A=result["results"]["A"][:1] * 100),
        lambda result: result["results"]["A"].pop(3),
        lambda result: result["results"]["B"][0].update(expected="refused"),
        lambda result: result["results"]["B"][0].update(line="B1"),
        lambda result: result["results"]["A"].append(result["results"]["A"][0]),
        lambda result: result["samples"]["A"].update(sha256="another"),
        lambda result: result["results"].pop("B"),
    ],
)
def test_a_result_that_is_not_the_pinned_sample_is_refused(full, change):
    live = copy.deepcopy(full.result) | {"mode": "live"}
    report.build(None, [live], NO_EFFORT, "now")
    change(live)
    with pytest.raises(ValueError, match="sample"):
        report.build(None, [live], NO_EFFORT, "now")


# The report ---------------------------------------------------------------------------------


def junit(path, *, failing="", when="2099-01-01T00:00:00+00:00"):
    cases = "".join(
        f'<testcase classname="{report.MATRIX}" name="test_scenario[{row.test_id}]">'
        + ("<failure/>" if row.test_id == failing else "")
        + "</testcase>"
        for row in SCENARIOS
    )
    path.write_text(
        f'<testsuites><testsuite timestamp="{when}" hostname="private-name">{cases}'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    return report.read_pytest(path, 0)


def test_without_a_live_run_nothing_live_is_met(tmp_path):
    offline = junit(tmp_path / "pytest.xml")
    part = report.build(offline, [], NO_EFFORT, "now")
    outcomes = [row[-1] for row in report.metric_rows(None, offline, NO_EFFORT)]
    assert outcomes == ["**Not evaluated**"] * 15 + ["**Met**"]
    assert "1 met, 0 not met, 15 not evaluated" in part
    assert "no live run of the 200 measured claims" in part and "private-name" not in part
    for number in dict.fromkeys(row.id for row in SCENARIOS):
        assert re.search(rf"^\| {number} \|.*\| Pass \|$", part, re.M)
    none = report.metric_rows(None, None, NO_EFFORT)
    assert {row[-1] for row in none} == {"**Not evaluated**"}


def test_a_failed_scenario_is_listed_and_fails_its_metrics(tmp_path, full):
    offline = junit(tmp_path / "pytest.xml", failing="O19: query error")
    part = report.build(offline, [], NO_EFFORT, "now")
    assert "- O19: query error: expected raised check_failed; failure" in part
    rows = {row[0]: row[-1] for row in report.metric_rows(full.result, offline, NO_EFFORT)}
    assert rows["Offline scenarios"] == rows["Intake flag correctness"] == "**Not met**"


def test_an_old_pytest_result_is_refused(tmp_path):
    junit(tmp_path / "pytest.xml", when="2026-12-01T00:00:00+00:00")
    with pytest.raises(ValueError, match="older than the code"):
        report.read_pytest(tmp_path / "pytest.xml", report.newest_code_change())
    assert report.read_pytest(tmp_path / "missing.xml", 0) is None


def test_scripted_results_never_count_as_live(tmp_path, full):
    with pytest.raises(ValueError, match="scripted"):
        report.build(None, [full.result], NO_EFFORT, "now")
    (tmp_path / "live-measured-1.json").write_text(json.dumps(full.result), encoding="utf-8")
    assert script.load_results(tmp_path) == []


def test_the_report_lists_every_run_failure_and_retry(full):
    """The scripted result stands in for a live one here, to test the layout only."""
    live = full.result | {"mode": "live"}
    early = live | {
        "started_at": "2026-12-01T00:00:00Z",
        "stopped": "spending cap",
        "results": {"A": live["results"]["A"][:1], "B": []},
    }
    trial = early | {"kind": "pilot", "stopped": "", "started_at": "2026-12-02T00:00:00Z"}
    trial["samples"] = {"pilot": {"sha256": FINGERPRINTS["pilot"]}}
    trial["results"] = {"pilot": []}
    part = report.build(None, [early, trial, live], NO_EFFORT, "now")
    assert part.count("| measured |") == 2 and part.count("| pilot |") == 1
    assert "spending cap" in part
    assert "3 throttled attempts, 2 runs with a retry that was sent" in part
    assert "**Invalid answers in metric A: 1**, of 3 claims that missed it. They do not put" in part
    assert "Failed, retried or otherwise unexpected claims: 4." in part
    for key in ("A-002", "A-004", "A-007", "A-010"):
        assert f"| {key} |" in part
    assert "do not show behaviour under production load" in part
    assert part.isascii()


def test_the_effort_needs_five_complete_measurements(tmp_path):
    path = tmp_path / "effort.json"
    claim = {
        "by_hand_seconds": 60,
        "by_hand_corrections": 1,
        "assistant_seconds": 30,
        "assistant_corrections": 0,
    }
    assert report.effort_score(path).outcome == "Not evaluated"
    for claims in ([claim] * 4, [claim] * 4 + [claim | {"assistant_seconds": None}]):
        path.write_text(json.dumps({"claims": claims}), encoding="utf-8")
        assert report.effort_score(path).outcome == "Not evaluated"
    path.write_text(json.dumps({"claims": [claim] * 5}), encoding="utf-8")
    found = report.effort_score(path)
    assert found.outcome == "Reported" and found.value.startswith("Engineer measurement, not")


def test_only_the_marked_part_of_the_report_changes():
    document = (report.DOCS / "evaluation.md").read_text(encoding="utf-8")
    changed = report.replace_part(document, f"{report.START}\nnew\n{report.END}")
    assert changed.split(report.START)[0] == document.split(report.START)[0]
    assert changed.split(report.END)[1] == document.split(report.END)[1]
    assert "## 1. NR-02 live gateway check" in document.split(report.START)[0]
    with pytest.raises(ValueError, match="marker"):
        report.replace_part("no markers", "part")
