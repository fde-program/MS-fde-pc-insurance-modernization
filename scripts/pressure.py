"""Reproduce the documented operational pressures against the local database.

Usage:
    uv run python -m scripts.pressure surge
    uv run python -m scripts.pressure list

`surge` replays the recorded wind-event FNOL v1 traffic (duplicates, payload
drift, bad codes, an expired policy) through the real HTTP contract into the
same SQLite file the UI reads. It needs no running server and makes no network
connection. The other pressures are driven by their own commands; `list`
prints all three with where to look for evidence.
"""

from __future__ import annotations

import argparse
import json

from fastapi.testclient import TestClient

from app.config import FIXTURES_DIR, Settings
from app.main import create_app

PRESSURES = """\
1. Duplicate/out-of-order intake   uv run python -m scripts.pressure surge
   Evidence: System evidence bridge card, fnol_submissions, audit fnol_v1.conflict rows.
2. Stale and quarantined mirror
   uv run python -m scripts.mirror_import fixtures/polaris/extract_0041.psv
   uv run python -m scripts.mirror_import fixtures/polaris/extract_0043.psv
   Evidence: mirror card + quarantine log on System evidence; open claim JVM-CL-260016
   keeps its frozen snapshot while policy JVM-HO-19307 shows CANCELLED.
3. Interrupted outbox delivery     approve a READY_DECISION claim, then
                                   uv run python -m scripts.dispatch_outbox --crash-after 1
                                   uv run python -m scripts.dispatch_outbox
   Evidence: outbox card, payment_instructions, duplicate ledger line in
   .local/outbox-dispatch.log for the interrupted instruction.
"""


SURGE_FIXTURE = FIXTURES_DIR / "fnol_v1" / "surge_wind_event.jsonl"


def replay_surge(settings: Settings) -> list[tuple[str, int, str]]:
    """Send the recorded traffic to the application on these settings, without any output."""
    app = create_app(settings)
    outcomes: list[tuple[str, int, str]] = []
    with TestClient(app) as client:
        for line in SURGE_FIXTURE.read_text().splitlines():
            payload = json.loads(line)
            response = client.post(
                "/api/v1/fnol",
                json=payload,
                headers={"X-Bridge-Key": settings.bridge_key},
            )
            body = response.json()
            label = body.get("errCd") or body.get("claimNo", "")
            summary = f"{body['status']} {label}"
            outcomes.append((payload["submissionId"], response.status_code, summary))
    return outcomes


def run_surge() -> None:
    outcomes = replay_surge(Settings.from_env())
    print(f"replayed  : {len(outcomes)} recorded v1 submissions from {SURGE_FIXTURE.name}")
    for submission_id, status_code, summary in outcomes:
        print(f"  {submission_id:<9} HTTP {status_code}  {summary}")
    print("evidence  : System evidence bridge card; claims register for new JVM-CL rows;")
    print("            audit log for fnol_v1.conflict; fnol_submissions for retry counters.")
    print("note      : outcomes depend on mirror state. After applying extract_0043, new")
    print("            FNOL against JVM-HO-19307 is rejected NOPOLICY while its open claim")
    print("            continues under the frozen snapshot.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pressure", choices=["surge", "list"])
    args = parser.parse_args()
    if args.pressure == "list":
        print(PRESSURES, end="")
        return
    run_surge()


if __name__ == "__main__":
    main()
