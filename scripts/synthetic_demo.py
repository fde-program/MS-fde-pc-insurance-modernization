"""Synthetic demo of the next-request assistant with the approved request lines (NR-11).

    uv run python -m scripts.synthetic_demo    # then open http://127.0.0.1:8767

It runs the real application on its own database, rebuilt at every start under
.local/synthetic-demo/ from the synthetic seed claims and the recorded partner submissions.
Only the lines in ``ACTIVATED_LINES`` are on, and only on a database that carries the demo
mark. The normal application is not changed: its ``APPROVED_LINES`` stays empty.

The application's own variables are removed from this process first, so the working database
and outbox ledger are never touched. Only the model settings are kept: with a configured FDE
gateway, "Prepare draft" makes real model calls. Without one the pages say that AI is
unavailable. Claim Brief answers are always off here; the recorded facts are shown.

An existing demo database is replaced only if it carries the demo mark. Any other file at its
place, a file beside it with one of SQLite's names, a link, and a path that is also a working
file stop the command, and nothing is changed.
"""

from __future__ import annotations

import os
import secrets
import socket
import stat
import sys
from collections.abc import Collection, Iterable, MutableMapping
from contextlib import closing, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import uvicorn

from app.config import PROJECT_ROOT, Settings
from app.db import connect, initialize, transaction
from app.modernization.next_request_demo import file_is_marked, write_mark
from app.modernization.next_request_rules import LINES
from app.modernization.policy_privacy import ClaimPseudonymizer
from app.seed import seed_database

if TYPE_CHECKING:
    from fastapi import FastAPI

# Request line -> date of its own demo activation approval by the claims manager. Change a line
# only in a reviewed change, together with the same date in the approval table of
# docs/tickets/NR-11-enable-scenarios-for-synthetic-demo.md: a test compares the two. No
# setting, option or web address changes this.
ACTIVATED_LINES: dict[str, str] = {
    "A": "2026-12-23",
    "B1": "2026-12-23",
    "B2": "2026-12-23",
}

DEMO_DIR = PROJECT_ROOT / ".local" / "synthetic-demo"
HOST, PORT = "127.0.0.1", 8767  # run.py uses 8765, the preview 8766
SESSION_COOKIE = "loss_desk_synthetic_demo_actor"
APPLICATION_VARIABLES = "LOSS_DESK_"
JOURNALS = ("-journal", "-wal", "-shm")  # what SQLite can leave beside a database
UNCHANGED = "Nothing was changed."
# The results of fixtures/fnol_v1/surge_wind_event.jsonl on the seeded policies, in order.
RECORDED_OUTCOMES = [
    ("RB-7731", "ACCEPTED"),
    ("RB-7731", "DUPLICATE"),
    ("RB-7733", "ACCEPTED"),
    ("RB-7731", "CONFLICT"),
    ("RB-7732", "REJECTED"),
    ("RB-7735", "ACCEPTED"),
    ("RB-7734", "REJECTED"),
    ("RB-7736", "REJECTED"),
]

URL = f"http://{HOST}:{PORT}"
GUIDE = """\
Synthetic demo. Synthetic data only. Nothing is sent.
  Lines on       {lines}
  AI drafting    {drafting}
  Claim Brief    AI answers are off in this demo; the recorded facts are shown
  Open {url} and choose Eli Brooks (adjuster), then:
    {url}/claims/JVM-CL-260015#next-request  driver statement waiting for verification (A)
    {url}/claims/JVM-CL-260016#next-request  nothing on file (B1, B2)
    {url}/claims/JVM-CL-260014#next-request  statement and estimate on file (B1, B2)
    {url}/claims/{partner}#next-request  partner claim with a possible intake conflict
    {url}/claims/JVM-CL-250902#next-request  denied claim: no request
Enter synthetic text only. Stop with Ctrl+C. Starting again rebuilds the demo database."""


class DemoStopped(Exception):
    """The demo cannot start. The message is for the person who started it."""


def demo_settings(folder: Path, model: Settings, lines: Collection[str]) -> Settings:
    """The demo's own settings. Only the model's come from ``model``."""
    unknown = sorted(set(lines) - set(LINES))
    if unknown:
        raise DemoStopped(f"Not a request line of the decision table: {', '.join(unknown)}.")
    return Settings(
        database_path=folder / "demo.db",
        outbox_ledger_path=folder / "outbox.log",
        policy_vector_cache_path=folder / "no-cache.sqlite3",
        session_cookie=SESSION_COOKIE,
        session_secret=secrets.token_hex(32),
        bridge_key=secrets.token_hex(32),
        environment_name="synthetic demo",
        seed_on_start=False,
        demo_lines=frozenset(lines),
        model_provider=model.model_provider,
        bedrock_model_id=model.bedrock_model_id,
        aws_region=model.aws_region,
        bedrock_input_usd_per_1k=model.bedrock_input_usd_per_1k,
        bedrock_output_usd_per_1k=model.bedrock_output_usd_per_1k,
        fde_gateway_base_url=model.fde_gateway_base_url,
    )


def remove_application_variables(environ: MutableMapping[str, str]) -> None:
    """The AWS credential chain is left alone. Names only; no value is read."""
    for name in [name for name in environ if name.upper().startswith(APPLICATION_VARIABLES)]:
        del environ[name]


def _side_files(database: Path) -> list[Path]:
    return [database.with_name(database.name + end) for end in JOURNALS]


def _files(settings: Settings) -> list[Path]:
    """Every file the application can open or delete with these settings."""
    database = settings.database_path
    ledger, cache = settings.outbox_ledger_path, settings.policy_vector_cache_path
    return [database, *_side_files(database), ledger, cache]


def _real(path: Path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _is_link(path: Path) -> bool:
    """A symbolic link, a Windows junction, or a file that also has another name."""
    if not os.path.lexists(path):
        return False
    status = os.lstat(path)
    return (
        os.path.islink(path)
        or os.path.isjunction(path)
        or (stat.S_ISREG(status.st_mode) and status.st_nlink > 1)
    )


def check_places(settings: Settings, application: Settings) -> None:
    """Stop if a demo file is, or leads to, a file of the normal application.

    It runs before any demo file is opened or deleted and looks at names and file status
    only. ``application`` has the paths configured in this terminal; the default ones are
    checked too.
    """
    folder, files = settings.database_path.parent, _files(settings)
    for place in (folder, *files):
        if _is_link(place):
            raise DemoStopped(
                f"{place} is a link or has a second name, so it can lead to another file. "
                f"{UNCHANGED} Remove the link yourself, then start again."
            )
    if os.path.lexists(folder) and not folder.is_dir():
        raise DemoStopped(f"{folder} is not a folder. {UNCHANGED} Move it away, then start again.")
    working = {_real(file) for own in (application, Settings()) for file in _files(own)}
    for file in files:
        if _real(file) in working:
            raise DemoStopped(
                f"{file} is also a working file of the application. {UNCHANGED} Remove "
                "LOSS_DESK_DB, LOSS_DESK_OUTBOX_LEDGER and LOSS_DESK_POLICY_VECTOR_CACHE from "
                "this terminal, or let them lead elsewhere, then start again."
            )


def clear_place(database: Path) -> None:
    """Delete the previous demo database, or stop if anything else is in its place.

    Only the database can carry the mark. A file beside it with one of SQLite's names could
    be anybody's, so it is never deleted: it stops the command.
    """
    for file in _side_files(database):
        if os.path.lexists(file):
            raise DemoStopped(
                f"{file} exists, and nothing shows that it belongs to the demo. {UNCHANGED} An "
                "interrupted demo can leave such a file. Look at it, move it away or delete it "
                "yourself, then start again."
            )
    if not os.path.lexists(database):
        return
    if not file_is_marked(database):
        raise DemoStopped(
            f"{database} exists and is not a marked demo database, or cannot be read. "
            f"{UNCHANGED} Move it away or delete it yourself, then start again."
        )
    try:
        database.unlink()
    except OSError as exc:
        raise DemoStopped(
            f"The previous demo database {database} is in use or cannot be deleted "
            f"({type(exc).__name__}). Close the program that uses it, then start again."
        ) from exc


def build_database(settings: Settings) -> None:
    """The mark first, then the seed claims, then the recorded partner submissions."""
    # Imported here because app.main also builds the normal application from the environment.
    from scripts.pressure import replay_surge

    clear_place(settings.database_path)
    initialize(settings.database_path)
    with transaction(settings.database_path) as connection:
        write_mark(connection)
    seed_database(settings.database_path, force=True)
    outcomes = replay_surge(replace(settings, model_provider="none"))
    if [(item, summary.split()[0]) for item, _, summary in outcomes] != RECORDED_OUTCOMES:
        raise DemoStopped(
            "The recorded partner submissions did not give the expected results, so the demo "
            "claims are not complete. Check the application and fixtures/fnol_v1."
        )


def build_demo_app(folder: Path, application: Settings, lines: Collection[str]) -> FastAPI:
    """``application`` holds the settings of this terminal: its model is used, its paths are
    kept away from."""
    settings = demo_settings(folder, application, lines)
    check_places(settings, application)
    build_database(settings)
    from app.main import create_app

    app = create_app(settings)
    app.state.policy_pseudonymizer = ClaimPseudonymizer()  # never the working log key
    return app


def guide(app: FastAPI) -> str:
    with closing(connect(app.state.settings.database_path)) as connection:
        [partner] = connection.execute(
            "SELECT c.claim_number FROM claims c JOIN fnol_submissions f ON f.claim_id = c.id "
            "WHERE f.conflict_count > 0"
        ).fetchone()
    problem = app.state.next_request_costs.problem
    if app.state.next_request_gateway is None:
        problem = "no FDE gateway configured"
    return GUIDE.format(
        lines=_listed(app.state.settings.demo_lines),
        drafting=f"unavailable: {problem}" if problem else "available; real model calls",
        url=URL,
        partner=partner,
    )


def _listed(lines: Iterable[str]) -> str:
    return ", ".join(sorted(lines)) or "none: every request shows Pending approval"


def main() -> int:
    application = Settings.from_env()
    remove_application_variables(os.environ)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as place:
        if os.name == "posix":  # there it only skips the wait after a stop, as uvicorn does
            place.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            place.bind((HOST, PORT))  # held from here on, so a second demo stops now
        except OSError:
            print(f"Stopped: port {PORT} is in use. Is the demo already open?", file=sys.stderr)
            return 1
        try:
            app = build_demo_app(DEMO_DIR, application, ACTIVATED_LINES)
        except DemoStopped as stopped:
            print(f"Stopped: {stopped}", file=sys.stderr)
            return 1
        print(guide(app), flush=True)
        # No access log: it would hold claim numbers.
        config = uvicorn.Config(app, host=HOST, port=PORT, access_log=False)
        with suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[place])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
