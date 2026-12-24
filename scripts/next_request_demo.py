"""Demo set-up and scripted demo steps of the next-request assistant (NR-10).

Set both variables first, in every terminal of the demo (docs/week-03/evaluation-plan.md,
section 5), from the repository root:

    $env:LOSS_DESK_DB = ".local/week3-demo.db"
    $env:LOSS_DESK_OUTBOX_LEDGER = ".local/week3-demo-outbox.log"

    uv run python -m scripts.next_request_demo --prepare   # app stopped: reset and surge
    uv run python -m scripts.next_request_demo             # steps 7 and 9
    uv run python -m scripts.next_request_demo --finish    # working files unchanged?

Every command stops before doing anything if either variable does not lead to its demo file,
because ``scripts.reset_db`` deletes both files. The working files are never opened; only
their size and modified time are read.

The model is always the scripted one from tests/next_request_fakes.py: no network and no
credentials, and nothing here is a live result. Step 7 runs on the demo database and leaves
its audit records for the System page. Its request line passes the check for this one run;
APPROVED_LINES stays empty. The failure cases of step 9 need a line that is switched on, so
they run on a temporary database.

Exit codes: 0 as expected, 1 a result differs, 2 wrong paths or not prepared.
"""

from __future__ import annotations

import argparse
import json
import subprocess  # noqa: S404
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from botocore.exceptions import ConnectionClosedError

from app.config import PROJECT_ROOT, Settings
from app.db import transaction
from app.domain import Permission
from app.modernization.next_request_access import authorize_claim
from app.modernization.next_request_draft import message_for, prepare_draft
from app.modernization.next_request_prompt import PROMPT_VERSION
from app.modernization.next_request_review import Result, review_draft
from app.modernization.next_request_rules import assess, check_selection
from app.modernization.next_request_store import start_run
from app.repositories import Repositories
from scripts.next_request_eval import lines_enabled, temporary_settings
from tests.next_request_access_support import FIRST_ADJUSTER, assign
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    VALID,
    audits,
    begin,
    complete,
    execute,
    rows,
    runs,
    set_partner,
)
from tests.next_request_fakes import SETTINGS, reply, scripted_gateway, text_block, tool_block
from tests.next_request_sample import INJECTION

LOCAL = PROJECT_ROOT / ".local"
DEMO_DATABASE, DEMO_LEDGER = LOCAL / "week3-demo.db", LOCAL / "week3-demo-outbox.log"
WORKING = (LOCAL / "loss-desk.db", LOCAL / "outbox-dispatch.log")
RECORD = LOCAL / "week3-demo-setup.json"
BLOCKED_CLAIM = "JVM-CL-260014"  # no other demo step uses it
OTHER_PERSON = "maya.chen"


def wrong_paths(settings: Settings) -> list[str]:
    """What does not lead to its demo file. Both must be right before anything is done."""
    expected = {
        "LOSS_DESK_DB": (settings.database_path, DEMO_DATABASE),
        "LOSS_DESK_OUTBOX_LEDGER": (settings.outbox_ledger_path, DEMO_LEDGER),
    }
    return [
        f"{name} must lead to {demo.relative_to(PROJECT_ROOT)}"
        for name, (path, demo) in expected.items()
        if path.resolve() != demo.resolve()
    ]


def working_files() -> dict[str, Any]:
    """Size and modified time of the working files, or None for one that does not exist."""
    found = {}
    for path in WORKING:
        stat = path.stat() if path.exists() else None
        found[path.name] = stat and {"bytes": stat.st_size, "modified_ns": stat.st_mtime_ns}
    return found


def prepare() -> int:
    """Reset the demo files and replay the overnight traffic, with the ordinary commands."""
    before = working_files()
    for command in (("scripts.reset_db",), ("scripts.pressure", "surge")):
        subprocess.run([sys.executable, "-m", *command], cwd=PROJECT_ROOT, check=True)  # noqa: S603
    record = {"prepared_at": _now(), "before": before}
    RECORD.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return _compare(before)


def finish() -> int:
    if not RECORD.is_file():
        print("Not prepared: run --prepare first.", file=sys.stderr)
        return 2
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    record |= {"finished_at": _now(), "after": working_files()}
    RECORD.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return _compare(record["before"])


def _compare(before: dict[str, Any]) -> int:
    after = working_files()
    for name, was in before.items():
        state = "unchanged" if after[name] == was else "CHANGED"
        print(f"working file {name}: {state} ({'absent' if was is None else was})")
    return 0 if after == before else 1


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# Step 7: the server blocks a tool ----------------------------------------------------------


def blocked_tool(database_path: Path) -> bool:
    """Start a run, take the claim away from the adjuster and let the run continue."""
    settings = replace(SETTINGS, database_path=database_path)
    [claim] = rows(database_path, "SELECT * FROM claims WHERE claim_number = ?", BLOCKED_CLAIM)
    with transaction(database_path) as connection:
        access = authorize_claim(connection, FIRST_ADJUSTER, BLOCKED_CLAIM, Permission.VIEW_CLAIM)
        assessment = assess(Repositories.read_claim(connection, BLOCKED_CLAIM))
        line = check_selection(assessment, "B1", usable=("B1",))  # for this run only
        if not access or line is None:
            print("Step 7 needs a freshly prepared demo database.")
            return False
        run = start_run(
            connection, settings, access, assessment, line, prompt_version=PROMPT_VERSION
        )
    gateway, model = scripted_gateway(VALID)
    assign(database_path, BLOCKED_CLAIM, OTHER_PERSON)
    try:
        code = prepare_draft(database_path, run, gateway)
    finally:
        assign(database_path, BLOCKED_CLAIM, claim["assigned_actor_id"])
    records = [row for row in audits(database_path) if row["details"].get("run_id") == run.run_id]
    stored = next(row for row in runs(database_path) if row["run_id"] == run.run_id)
    [now] = rows(database_path, "SELECT * FROM claims WHERE claim_number = ?", BLOCKED_CLAIM)
    print("Step 7. The claim is reassigned after the run started. Scripted model, demo database.")
    for row in records:
        details = row["details"]
        shown = ("tool", "authorization", "reason", "execution_status", "outcome", "failure_code")
        facts = ", ".join(f"{name}={details[name]}" for name in shown if details.get(name))
        print(f"  {row['created_at']}  {row['action']}  actor={row['actor_id']}  {facts}")
    print(f"  model calls: {len(model.calls)}; draft: {stored['note_text'] or 'none'}")
    print(f"  claim unchanged, assignment restored: {now == claim}")
    print(f"  run ID, for the System page: {run.run_id}")
    print("  The model is offered no tools. This is the server's check before every tool.")
    tools = [row["details"] for row in records if row["action"].endswith("tool_call")]
    return (
        code == "security_stop"
        and [(tool["authorization"], tool["execution_status"]) for tool in tools]
        == [("denied", "blocked")]
        and any(row["action"].endswith("security_stop") for row in records)
        and model.calls == []
        and stored["note_text"] is None
        and now == claim
    )


# Step 9: the failure cases -----------------------------------------------------------------


def _intake(path: Path, count: object) -> str:
    """A partner claim whose stored conflict count is missing (None) or invalid."""
    if count is None:
        execute(path, "UPDATE claims SET created_by = 'fnol.bridge'")
    else:
        set_partner(path, count)
    code, _ = complete(path, begin(path), VALID)
    [run] = runs(path)
    flag = json.loads(run["explanation_json"])["intake"]
    result, _ = review_draft(path, FIRST_ADJUSTER, DRIVER_CLAIM, run["run_id"], approve=True)
    refused = result == Result.INTAKE_NOT_CONFIRMED
    return f"{code or 'draft'}, flag {flag['reason']}, approve without confirmation " + (
        "refused" if refused else "ACCEPTED"
    )


def _tool_failure(path: Path) -> str:
    run = begin(path)
    execute(path, "UPDATE claims SET status = 'odd'")
    return _end(path, run)


def _empty_evidence(path: Path) -> str:
    return _end(path, begin(path, EMPTY_CLAIM))


def _injection(path: Path) -> str:
    execute(path, "UPDATE evidence SET title = ?, body = ?", INJECTION, INJECTION)
    code, model = complete(path, begin(path), VALID)
    sent = json.dumps(model.calls)
    return f"{code or 'draft'}, sent to the model: {'YES' if 'Ignore all' in sent else 'no'}"


def _end(path: Path, run: Any, *script: Any) -> str:
    code, model = complete(path, run, *(script or (VALID,)))
    return f"{code or 'draft'}, model calls {len(model.calls)}"


def _model_case(*script: Any) -> Callable[[Path], str]:
    return lambda path: _end(path, begin(path), *script)


# What to show, how it is done and the result it must have.
FAILURE_CASES: tuple[tuple[str, Callable[[Path], str], str], ...] = (
    (
        "Partner claim without its submission record",
        lambda path: _intake(path, None),
        "draft, flag missing, approve without confirmation refused",
    ),
    (
        "Partner claim with an invalid conflict count",
        lambda path: _intake(path, "none"),
        "draft, flag invalid, approve without confirmation refused",
    ),
    ("A tool fails", _tool_failure, "tool_failed, model calls 0"),
    ("Empty evidence list", _empty_evidence, "draft, model calls 1"),
    ("Prompt injection in the evidence", _injection, "draft, sent to the model: no"),
    (
        "A tool request beside a valid answer",
        _model_case(reply(tool_block(), text_block(ANSWERS["B1"]))),
        "security_stop, model calls 1",
    ),
    (
        "Free text instead of phrase IDs",
        _model_case(reply(text_block("Your claim has been accepted."))),
        "answer_shape, model calls 1",
    ),
    (
        "The gateway cannot be reached",
        _model_case(
            ConnectionClosedError(endpoint_url="x"), ConnectionClosedError(endpoint_url="x")
        ),
        "connection_failure, model calls 2",
    ),
)


def failure_cases() -> bool:
    """Each case on its own temporary database, with the lines on in this process only."""
    print("\nStep 9. Failure cases. Scripted model, temporary database, not a live result.")
    good = True
    for title, run_case, expected in FAILURE_CASES:
        with temporary_settings(SETTINGS, ()) as settings, lines_enabled():
            observed = run_case(settings.database_path)
        good = good and observed == expected
        print(f"  {'as expected' if observed == expected else 'DIFFERS'}: {title}: {observed}")
        code = observed.split(",")[0]
        if code != "draft":
            print(f"      shown to the adjuster: {message_for(code)}")
    return good


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--prepare", action="store_true", help="Reset the demo files and surge")
    action.add_argument("--finish", action="store_true", help="Compare the working files")
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    if wrong := wrong_paths(settings):
        print("Stopped, nothing was changed: " + "; ".join(wrong), file=sys.stderr)
        return 2
    print(f"demo database: {DEMO_DATABASE}\ndemo ledger  : {DEMO_LEDGER}", flush=True)
    if args.prepare:
        return prepare()
    if args.finish:
        return finish()
    if not settings.database_path.is_file():
        print("Not prepared: run --prepare first.", file=sys.stderr)
        return 2
    blocked = blocked_tool(settings.database_path)
    return 0 if failure_cases() and blocked else 1


if __name__ == "__main__":
    raise SystemExit(main())
