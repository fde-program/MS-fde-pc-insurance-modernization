"""Demo preview of the next-request panel for scenarios A and B (NR-04).

    uv run python -m scripts.next_request_preview    # then open http://127.0.0.1:8766

It runs the real application on its own synthetic database, rebuilt at every start under
.local/next-request-preview/. It removes the application, gateway and AWS variables from its
own process first, so the working database and outbox ledger are never touched and no model
or search provider is configured. It has its own session cookie: choosing a role here does
not change the role in the normal application in the same browser.

Every page carries a "Demo preview" strip. Nothing is switched on: APPROVED_LINES stays
empty, and the normal application (run.py) has no setting that turns the preview on. Choosing
a request changes no data; the other claim forms still work, on the preview database only.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import MutableMapping
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from app.config import PROJECT_ROOT, Settings
from app.modernization.policy_privacy import ClaimPseudonymizer
from app.seed import seed_database
from tests.next_request_access_support import SECOND_CLAIM, add_second_adjuster

PREVIEW_DIR = PROJECT_ROOT / ".local" / "next-request-preview"
PORT = 8766  # run.py uses 8765
SESSION_COOKIE = "loss_desk_preview_actor"
IGNORED_VARIABLES = ("LOSS_DESK_", "FDE_", "AWS_")

CLAIMS = f"http://127.0.0.1:{PORT}/claims"
GUIDE = f"""\
Demo preview of the next-request panel. Synthetic data only; not switched on.
  Open  http://127.0.0.1:{PORT}  and choose Eli Brooks (adjuster), then:
    {CLAIMS}/JVM-CL-260015#next-request  scenario A: driver statement waiting for review
    {CLAIMS}/JVM-CL-260016#next-request  scenario B: nothing on file, choose a document
    {CLAIMS}/JVM-CL-260014#next-request  scenario B: statement and estimate on file
    {CLAIMS}/JVM-CL-250902#next-request  decided claim: no request needed
    {CLAIMS}/{SECOND_CLAIM}  assigned to another adjuster: no panel
  Sam Rivers (second adjuster, exists only in this preview): panel on {SECOND_CLAIM} only
  Any other role: no panel
Stop with Ctrl+C."""


def ignore_environment(environ: MutableMapping[str, str]) -> None:
    """Remove every variable the application would read. Names only; no value is read."""
    for name in [name for name in environ if name.upper().startswith(IGNORED_VARIABLES)]:
        del environ[name]


def build_preview_app(folder: Path) -> FastAPI:
    # Imported here because app.main also builds the normal application from the environment.
    from app.main import create_app

    settings = Settings(
        database_path=folder / "preview.db",
        outbox_ledger_path=folder / "outbox.log",
        policy_vector_cache_path=folder / "no-cache.sqlite3",
        session_cookie=SESSION_COOKIE,
        session_secret=secrets.token_hex(32),
        environment_name="demo preview",
        seed_on_start=False,
    )
    seed_database(settings.database_path, force=True)
    add_second_adjuster(settings.database_path)
    app = create_app(settings)
    app.state.policy_pseudonymizer = ClaimPseudonymizer()  # never the working log key
    app.state.next_request_preview = True
    return app


def main() -> None:
    ignore_environment(os.environ)
    app = build_preview_app(PREVIEW_DIR)
    print(GUIDE, flush=True)
    # No access log: it would hold claim numbers and the chosen request.
    uvicorn.run(app, host="127.0.0.1", port=PORT, reload=False, access_log=False)


if __name__ == "__main__":
    main()
