"""Next-request live check (NR-02). Dry run by default; the live call needs --live.

Usage:
    uv run python -m scripts.next_request_live_check          # dry run, no model call
    uv run python -m scripts.next_request_live_check --live   # one live call

Makes one structured call through the FDE gateway with a synthetic item and phrase
catalog. No claim is read and no database is opened. Dry run writes the exact request
for a person to review. The live run needs the variables in docs/operations.md, set by
a person in their own session. It records pass or fail per point, latency, tokens and
estimated cost under .local/next-request-live-check/, never the reply or the gateway URL.

Exit codes: 0 passed, 1 failed, 2 not configured or bad arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT, Settings
from app.modernization.bedrock import NextRequestGateway, build_next_request_gateway
from app.modernization.contracts import ModelRequest

DEFAULT_OUT = PROJECT_ROOT / ".local" / "next-request-live-check"
MAX_SECONDS = 25.0
MAX_OUTPUT_TOKENS = 200

# Synthetic: not the decision table's items or wording, which need their own approval.
ITEM_ID = "sample_item"
LEADS = {"S1": "Please send", "S2": "Could you send"}
CLOSINGS = {"E1": "Thanks.", "E2": "Many thanks."}
KEYS = {"item_id", "lead_id", "closing_ids"}

# v2: v1 only said "no code fence", and both live replies on 2026-12-22 were fenced.
PROMPT_VERSION = "next-request-live-check-v2"
# The example's IDs are not in the catalog above, so a copied example fails the check.
EXAMPLE_REPLY = '{"item_id": "example_item", "lead_id": "X1", "closing_ids": ["Y1"]}'
INSTRUCTIONS = f"""You choose phrase IDs for a short request. Reply with one JSON object only.
The first character of your reply must be {{ and the last must be }}.
Write plain text, not Markdown, with nothing before or after the object.

The object has exactly these keys:
- "item_id": the given item ID, copied exactly
- "lead_id": one ID from "openings"
- "closing_ids": a list of zero to two different IDs from "closings"
Use IDs only; never write the phrases themselves.

Example of a complete reply, for different input:
{EXAMPLE_REPLY}"""


def build_request() -> ModelRequest:
    content = {"item_id": ITEM_ID, "openings": LEADS, "closings": CLOSINGS}
    return ModelRequest(
        feature="next_request_live_check",
        prompt_version=PROMPT_VERSION,
        input_text=json.dumps(content, indent=2),
        max_output_units=MAX_OUTPUT_TOKENS,
        instructions=INSTRUCTIONS,
    )


def parse_answer(text: str) -> dict[str, Any] | None:
    """The answer if the whole reply is one raw JSON object, or None.

    Strict on purpose: no code fence, no other text and no repeated key.
    """

    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("repeated key")
        return dict(pairs)

    try:
        data = json.loads(text, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def ids_are_valid(answer: dict[str, Any]) -> bool:
    closings = answer.get("closing_ids")
    return (
        answer.get("item_id") == ITEM_ID
        and isinstance(answer.get("lead_id"), str)
        and answer["lead_id"] in LEADS
        and isinstance(closings, list)
        and all(isinstance(item, str) and item in CLOSINGS for item in closings)
        and len(closings) == len(set(closings)) <= 2
    )


def dry_run(out_dir: Path) -> int:
    """Write the exact request for review. Creates no gateway and makes no call."""
    out_dir.mkdir(parents=True, exist_ok=True)
    request = build_request()
    path = out_dir / "dry-run-request.txt"
    path.write_text(
        f"=== instructions ===\n{request.instructions}\n\n=== input ===\n{request.input_text}\n",
        encoding="utf-8",
    )
    print(f"Dry run: no call made. Request written to {path}. Review it before --live.")
    return 0


def live_check(
    gateway: NextRequestGateway, out_dir: Path, clock: Callable[[], float] = time.perf_counter
) -> int:
    """Make one call and record each acceptance point. Returns 0 only if all pass."""
    # The record file is created first, so a call is never spent without a place to record it.
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"live-check-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.json"
    path.touch()
    started = clock()
    result = gateway.complete(build_request())
    seconds = clock() - started
    answer = None if result.fallback_used else parse_answer(result.output_text)
    checks = {
        "gateway_endpoint_verified": gateway.endpoint_verified,
        "call_succeeded": not result.fallback_used,
        "json_with_exact_keys": answer is not None and set(answer) == KEYS,
        "ids_valid": answer is not None and ids_are_valid(answer),
        "usage_reported": result.input_units > 0 and result.output_units > 0,
        "within_time_limit": seconds <= MAX_SECONDS,
    }
    passed = all(checks.values())
    priced = gateway.input_usd_per_1k is not None and gateway.output_usd_per_1k is not None
    record = {
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "passed": passed,
        "checks": checks,
        "failure_reason": result.fallback_reason,
        "code_fence_used": result.output_text.lstrip().startswith("```"),
        "prompt_version": PROMPT_VERSION,
        "model": gateway.model_id,
        "region": gateway.region,
        "latency_ms": round(seconds * 1000),
        "input_tokens": result.input_units,
        "output_tokens": result.output_units,
        "estimated_cost_usd": result.estimated_cost_usd if priced else "not estimated",
    }
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps(record, indent=2))
    print(f"\n{'PASSED' if passed else 'FAILED'}. Record: {path}")
    if not passed:
        print(
            "Rerun once. If it fails again, AI drafting stays off: record both results and "
            "tell the AI platform administrator."
        )
    return 0 if passed else 1


def _inside_local(path: Path) -> bool:
    return path.resolve().is_relative_to((PROJECT_ROOT / ".local").resolve())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,  # only the exact --live may start a live call
    )
    parser.add_argument("--live", action="store_true", help="Make one live call")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Folder under .local/")
    args = parser.parse_args(argv)
    if not _inside_local(args.out):
        print("--out must be inside .local/", file=sys.stderr)
        return 2
    if not args.live:
        return dry_run(args.out)
    gateway = build_next_request_gateway(Settings.from_env())
    if gateway is None:
        print(
            "Not configured: set the provider, model ID, region and FDE_GATEWAY_BASE_URL. "
            "See docs/operations.md.",
            file=sys.stderr,
        )
        return 2
    return live_check(gateway, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
