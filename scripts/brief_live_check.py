"""Claim Brief live check (JV-06). Dry run by default; a live call needs --live.

Usage:
    uv run python -m scripts.brief_live_check              # dry run, no model call
    uv run python -m scripts.brief_live_check --live       # live, 2 runs per case

Cases: the five seeded claims plus a conflict case (two disagreeing statements
appended to JVM-CL-260014 in a separate copy of the database). The databases and
all output are written under .local/brief-live-check/; the working database is
never touched.

Dry run writes each exact model request (instructions and input) to
dry-run/<case>.txt for a person to review, and checks that no private value from
the claim appears in it. Live runs need LOSS_DESK_MODEL_PROVIDER=bedrock, the
model ID, the region and AWS credentials in the shell (see docs/operations.md).
They record the outcome, guard rule, tokens and latency per run, plus accepted
answers for a person to check against the claim page.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.config import PROJECT_ROOT, Settings
from app.modernization.bedrock import build_brief_gateway
from app.modernization.claim_brief_model import (
    AS400_RE,
    JVM_ID_RE,
    build_model_input,
    generate_answers,
)
from app.modernization.contracts import ModelGateway
from app.repositories import Repositories
from app.seed import seed_database
from app.services.evidence import EvidenceService

DEFAULT_OUT = PROJECT_ROOT / ".local" / "brief-live-check"
SEEDED_CLAIMS = (
    "JVM-CL-250871",
    "JVM-CL-250902",
    "JVM-CL-260014",
    "JVM-CL-260015",
    "JVM-CL-260016",
)
CONFLICT_CLAIM = "JVM-CL-260014"
CONFLICTING_STATEMENTS = (
    (
        "Neighbour statement",
        "Neighbour statement: the branch came down around 11:00 local time, "
        "well before the wind picked up in the afternoon.",
        "Neighbour call simulation",
    ),
    (
        "Contractor note",
        "Contractor note: no branch was found on the garage roof at inspection; "
        "the roofing damage looks like older wear.",
        "Contractor visit simulation",
    ),
)


@dataclass(frozen=True, slots=True)
class Case:
    label: str
    db_path: Path
    claim_number: str


def prepare_cases(out_dir: Path) -> list[Case]:
    """Fresh seeded databases under out_dir: one plain, one with the conflict appended."""
    out_dir.mkdir(parents=True, exist_ok=True)
    plain = out_dir / "seed.db"
    conflict = out_dir / "conflict.db"
    seed_database(plain, force=True)
    seed_database(conflict, force=True)
    repositories = Repositories(conflict)
    actor = repositories.get_actor("eli.brooks")
    service = EvidenceService(repositories)
    for title, body, source in CONFLICTING_STATEMENTS:
        service.add(
            actor=actor,
            claim_number=CONFLICT_CLAIM,
            title=title,
            category="statement",
            source=source,
            body=body,
        )
    cases = [Case(claim, plain, claim) for claim in SEEDED_CLAIMS]
    cases.append(Case("conflict-case", conflict, CONFLICT_CLAIM))
    return cases


def dry_run(cases: list[Case], out_dir: Path) -> int:
    """Write each exact request for review. Creates no gateway and makes no call."""
    target = out_dir / "dry-run"
    target.mkdir(parents=True, exist_ok=True)
    leaks = 0
    for case in cases:
        claim = Repositories(case.db_path).get_claim(case.claim_number)
        brief_input = build_model_input(claim)
        request = brief_input.request
        raw = f"{request.instructions}\n{request.input_text}"
        sent = raw.lower()
        found = [value for value in brief_input.private_values if value and value in sent]
        found += re.findall(AS400_RE, raw) + re.findall(JVM_ID_RE, raw)
        leaks += len(found)
        (target / f"{case.label}.txt").write_text(
            "=== instructions ===\n"
            f"{request.instructions}\n\n"
            "=== input ===\n"
            f"{request.input_text}\n",
            encoding="utf-8",
        )
        print(
            f"{case.label:15} aliases={len(brief_input.aliases)} "
            f"input_chars={len(request.input_text)} private_values_found={len(found)}"
        )
    print(f"\nRequests written to {target}. Review one before any live run.")
    return 1 if leaks else 0


def live_run(
    cases: list[Case],
    out_dir: Path,
    runs: int,
    gateway: ModelGateway,
    clock: Callable[[], float] = time.perf_counter,
) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = out_dir / f"live-results-{stamp}.json"
    results = []
    for case in cases:
        claim = Repositories(case.db_path).get_claim(case.claim_number)
        for run in range(1, runs + 1):
            started = clock()
            outcome = generate_answers(claim, gateway)
            latency_ms = round((clock() - started) * 1000)
            result = outcome.result
            record = {
                "case": case.label,
                "run": run,
                "state": outcome.state,
                "reason": outcome.reason,
                "model": result.model if result else "",
                "tokens_in": result.input_units if result else 0,
                "tokens_out": result.output_units if result else 0,
                "latency_ms": latency_ms,
                "answers": [],
                "conflicts": [],
                # Position of a guard failure only; never reply text.
                "detail": outcome.guard.detail if outcome.guard else "",
            }
            if outcome.state == "ai" and outcome.guard is not None:
                record["answers"] = [
                    {
                        "question": answer.question,
                        "statements": [_statement(s) for s in answer.statements],
                    }
                    for answer in outcome.guard.answers
                ]
                record["conflicts"] = [_statement(s) for s in outcome.guard.conflicts]
            results.append(record)
            # Written after every run so an interrupted check keeps what it observed.
            path.write_text(json.dumps(results, indent=2), encoding="utf-8")
            print(
                f"{case.label:15} run {run}: {outcome.state:8} {outcome.reason or '-':20} "
                f"{record['detail'] or '-':45} "
                f"tokens {record['tokens_in']}/{record['tokens_out']} {latency_ms} ms"
            )
    total_in = sum(r["tokens_in"] for r in results)
    total_out = sum(r["tokens_out"] for r in results)
    print(f"\nTotal tokens in/out: {total_in}/{total_out}. Results: {path}")
    return path


def _statement(statement) -> dict:
    return {
        "text": statement.text,
        "citations": [c.evidence_number or c.alias for c in statement.citations],
    }


def _inside_local(path: Path) -> bool:
    try:
        path.resolve().relative_to((PROJECT_ROOT / ".local").resolve())
    except ValueError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Call the configured model")
    parser.add_argument("--runs", type=int, default=2, help="Runs per case in live mode")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Folder under .local/")
    args = parser.parse_args(argv)

    if not _inside_local(args.out):
        print("--out must be inside .local/", file=sys.stderr)
        return 2
    if not args.live:
        return dry_run(prepare_cases(args.out), args.out)

    gateway = build_brief_gateway(Settings.from_env())
    if gateway is None:
        print("No model provider configured. See docs/operations.md.", file=sys.stderr)
        return 2
    live_run(prepare_cases(args.out), args.out, max(1, args.runs), gateway)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
