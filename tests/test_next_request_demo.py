"""NR-10: the demo script. Scripted model, temporary files, no network."""

from __future__ import annotations

import json

import pytest

from app.modernization import next_request_draft as draft
from app.modernization import next_request_rules as rules
from app.seed import seed_database
from scripts import next_request_demo as demo
from tests.next_request_draft_support import audits, business_tables, execute, ledger, runs
from tests.next_request_fakes import isolate_network


@pytest.fixture(autouse=True)
def files(monkeypatch, tmp_path):
    """The demo and the working files, all inside the test's own folder."""
    isolate_network(monkeypatch, tmp_path)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(demo, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(demo, "DEMO_DATABASE", tmp_path / "week3-demo.db")
    monkeypatch.setattr(demo, "DEMO_LEDGER", tmp_path / "week3-demo-outbox.log")
    monkeypatch.setattr(demo, "WORKING", (tmp_path / "loss-desk.db", tmp_path / "dispatch.log"))
    monkeypatch.setattr(demo, "RECORD", tmp_path / "setup.json")
    (tmp_path / "loss-desk.db").write_bytes(b"working data, not a database")
    monkeypatch.setenv("LOSS_DESK_DB", str(tmp_path / "week3-demo.db"))
    monkeypatch.setenv("LOSS_DESK_OUTBOX_LEDGER", str(tmp_path / "week3-demo-outbox.log"))
    return tmp_path


@pytest.mark.parametrize("arguments", [["--prepare"], ["--finish"], []])
@pytest.mark.parametrize("name", ["LOSS_DESK_DB", "LOSS_DESK_OUTBOX_LEDGER"])
@pytest.mark.parametrize("value", [None, "loss-desk.db"])
def test_one_wrong_path_stops_everything(files, monkeypatch, capsys, arguments, name, value):
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, str(files / value))
    for function in ("prepare", "finish", "blocked_tool", "failure_cases"):
        monkeypatch.setattr(demo, function, lambda *a: pytest.fail("something was done"))
    before = sorted(files.iterdir())
    assert demo.main(arguments) == 2
    assert name in capsys.readouterr().err and sorted(files.iterdir()) == before


def test_the_real_paths_are_the_ones_of_the_ticket(monkeypatch):
    monkeypatch.undo()
    names = [path.relative_to(demo.PROJECT_ROOT).as_posix() for path in demo.WORKING]
    assert names == [".local/loss-desk.db", ".local/outbox-dispatch.log"]
    assert demo.DEMO_DATABASE == demo.PROJECT_ROOT / ".local" / "week3-demo.db"
    assert demo.DEMO_LEDGER == demo.PROJECT_ROOT / ".local" / "week3-demo-outbox.log"


def test_the_set_up_resets_replays_and_compares_the_working_files(files, monkeypatch, capsys):
    commands = []
    monkeypatch.setattr(
        demo.subprocess, "run", lambda command, **options: commands.append(command[2:])
    )
    assert demo.main(["--prepare"]) == 0
    assert commands == [["scripts.reset_db"], ["scripts.pressure", "surge"]]
    assert "dispatch.log: unchanged (absent)" in capsys.readouterr().out
    assert demo.main(["--finish"]) == 0
    record = json.loads((files / "setup.json").read_text(encoding="utf-8"))
    assert record["before"] == record["after"] and record["before"]["dispatch.log"] is None
    (files / "dispatch.log").write_text("a line", encoding="utf-8")
    assert demo.main(["--finish"]) == 1
    assert "dispatch.log: CHANGED" in capsys.readouterr().out


def test_nothing_runs_before_the_set_up(capsys):
    assert demo.main([]) == demo.main(["--finish"]) == 2
    assert capsys.readouterr().err.count("run --prepare first") == 2


def test_the_blocked_tool_leaves_its_records_and_nothing_else(files, capsys):
    path = files / "week3-demo.db"
    seed_database(path, force=True)
    before = business_tables(path)
    for number in (1, 2):  # it can be shown again
        assert demo.blocked_tool(path) is True
        assert len(runs(path)) == len(audits(path, "tool_call")) == number
    assert business_tables(path) == before and ledger(path) == []
    assert [row["details"]["execution_status"] for row in audits(path, "tool_call")] == [
        "blocked",
        "blocked",
    ]
    assert len(audits(path, "security_stop")) == 2
    printed = capsys.readouterr().out
    assert "authorization=denied" in printed and "model calls: 0; draft: none" in printed
    assert rules.APPROVED_LINES == frozenset()


def test_the_blocked_tool_needs_a_claim_that_offers_the_request(files):
    path = files / "week3-demo.db"
    seed_database(path, force=True)
    execute(path, "UPDATE claims SET status = 'DENIED'")
    assert demo.blocked_tool(path) is False and runs(path) == []


def test_every_failure_case_gives_its_expected_result(monkeypatch, capsys):
    assert demo.failure_cases() is True
    assert rules.APPROVED_LINES == frozenset()
    assert "DIFFERS" not in capsys.readouterr().out
    title, case, _ = demo.FAILURE_CASES[0]
    monkeypatch.setattr(demo, "FAILURE_CASES", ((title, case, "something else"),))
    assert demo.failure_cases() is False
