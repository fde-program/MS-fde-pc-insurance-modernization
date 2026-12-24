"""Scores and report of the next-request evaluation (NR-10).

    uv run pytest --junitxml=.local/next-request-eval/pytest.xml
    uv run python -m scripts.next_request_eval --report

Reads the pytest result, the live result files and the engineer's timing file, and replaces
the marked part of docs/week-03/evaluation.md. It runs no scenario and calls no model. The
metric names, thresholds and their status are read from the evaluation plan, so the report
cannot state other ones. Scripted and live results are never added up or mixed. A threshold
is "Met" only when its whole live sample was measured.
"""

from __future__ import annotations

import json
import math
import re
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - only the local pytest result is read
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median
from typing import Any

from app.config import PROJECT_ROOT
from app.modernization.next_request_audit import NOT_SENT
from app.modernization.next_request_store import MAX_ATTEMPTS
from scripts.next_request_eval import SCRIPTED, load_results
from tests.next_request_sample import DRAFT, SampleClaim, fingerprint, pilot, sample_a, sample_b
from tests.next_request_scenarios import SCENARIOS

DOCS = PROJECT_ROOT / "docs" / "week-03"
START, END = "<!-- NR-10 generated results: start -->", "<!-- NR-10 generated results: end -->"
MATRIX = "tests.test_next_request_scenario_matrix"

MET, NOT_MET, NOT_EVALUATED, REPORTED = "Met", "Not met", "Not evaluated", "Reported"
SAMPLE_SIZE, NEEDED, LIMIT_MS = 100, 95, 120_000
TOOL_SUCCESS, RUN_COST_USD, CLAIM_COST_USD = 0.98, 0.01, 0.05
AT_RISK = 3  # invalid answers in A: more than half of the five failures that A allows
SENT_NOTHING = ("started", NOT_SENT)  # a charged attempt whose request never left

FAILURE_CLASSES = {
    "timeout": ("timeout", "deadline"),
    "provider": (
        "throttled", "service_error", "connection_failure", "access_denied", "not_configured",
        "missing_credentials", "malformed_response",
    ),
    "invalid output": (
        "answer_shape", "answer_item", "answer_wording", "output_truncated", "content_filtered",
    ),
    "budget": ("claim_budget_used", "prompt_too_large"),
    "security": ("security_stop",),
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Score:
    outcome: str
    value: str


# Scores of one live run ---------------------------------------------------------------------


def failure_class(code: str) -> str:
    if code.startswith("not started"):
        return "not started"
    return next((name for name, codes in FAILURE_CLASSES.items() if code in codes), "other")


def failure_of(record: dict[str, Any]) -> str:
    """Why the claim did not get its expected result, or "". A correct refusal is no failure."""
    if record["correct"]:
        return ""
    if record["draft_checks"]:
        return "draft_not_delivered" if record["expected"] == DRAFT else "wrong_outcome"
    if record["runs"]:
        return record["failure_code"] or "run_not_ended"
    if record["expected"] == DRAFT:
        return f"not started: {record['submission']}"
    return "wrong_outcome"


def in_time(record: dict[str, Any]) -> bool:
    return record["correct"] and record["latency_ms"] <= LIMIT_MS


def p95(values: list[int]) -> int:
    """Nearest rank: the smallest measured value that at least 95% do not exceed."""
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


@dataclass(frozen=True, slots=True)
class Cost:
    """Of one claim's run, in US dollars."""

    known: float  # what the attempts with reported use cost
    unknown: int  # attempts without reported use: their cost is unknown, not zero
    bound: float  # known, plus the worst case of every unknown attempt


def cost_of(record: dict[str, Any], worst_attempt_usd: float) -> Cost:
    found = [item.get("estimated_cost_usd") for item in record["attempts"]]
    known = sum(cost for cost in found if cost is not None)
    unknown = found.count(None)
    return Cost(known, unknown, known + unknown * worst_attempt_usd)


def sent(record: dict[str, Any]) -> int:
    """Attempts whose request left the application. A charge alone does not show that."""
    return sum(attempt["status"] not in SENT_NOTHING for attempt in record["attempts"])


def model_attempts(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every attempt that may have used the model. One that was never sent used nothing."""
    return [
        attempt
        for record in records
        for attempt in record["attempts"]
        if attempt["status"] != NOT_SENT
    ]


def estimate_text(records: list[dict[str, Any]]) -> str:
    """The cost of the reported token use at the configured prices. What is unknown is said to
    be unknown: a sum over some of the attempts is only a lower limit."""
    found = [attempt.get("estimated_cost_usd") for attempt in model_attempts(records)]
    known = [cost for cost in found if cost is not None]
    if not known:
        return f"unknown ({len(found)} attempts without full usage)" if found else "no model call"
    text = f"USD {sum(known):.8f}"
    if len(known) == len(found):
        return text
    return f"at least {text} ({len(found) - len(known)} of {len(found)} attempts unknown)"


def usage_text(records: list[dict[str, Any]]) -> str:
    """Reported tokens. Input and output can be missing on their own."""
    attempts = model_attempts(records)
    if not attempts:
        return "no tokens used"
    parts, known = [], []
    for kind in ("input", "output"):
        counts = [attempt.get(f"{kind}_tokens") for attempt in attempts]
        reported = [count for count in counts if count is not None]
        known.append([count is not None for count in counts])
        if not reported:
            parts.append(f"{kind} tokens unknown")
        else:
            least = "" if len(reported) == len(counts) else "at least "
            parts.append(f"{least}{sum(reported)} {kind} tokens")
    both = [sum(pair) for pair in zip(*known, strict=True)]
    return (
        f"{' and '.join(parts)}. Usage reported in full for {both.count(2)} of {len(attempts)} "
        f"attempts, in part for {both.count(1)}, not at all for {both.count(0)}"
    )


def share(count: int, total: int) -> str:
    return f"{count} of {total}" + (f" ({count / total:.1%})" if total else "")


def threshold(good: int, done: int, needed: int, total: int) -> str:
    """Met only on the whole sample. Not met as soon as it cannot be reached any more."""
    if done - good > total - needed:
        return NOT_MET
    return MET if done >= total else NOT_EVALUATED


def limit(violations: int, complete: bool) -> str:
    if violations:
        return NOT_MET
    return MET if complete else NOT_EVALUATED


def pinned_samples() -> dict[str, tuple[SampleClaim, ...]]:
    return {"A": sample_a(), "B": sample_b()}


def check_result(result: dict[str, Any]) -> None:
    """Refuse a result that is not a run over the pinned claims, each once and in order."""
    samples = {"pilot": pilot()} if result["kind"] == "pilot" else pinned_samples()
    name = result.get("file", "the result")
    if set(result["results"]) != set(samples) or set(result["samples"]) != set(samples):
        raise ValueError(f"{name} does not have the samples {', '.join(samples)}")
    for key, sample in samples.items():
        if result["samples"][key]["sha256"] != fingerprint(sample):
            raise ValueError(f"{name}: sample {key} is not the pinned one")
    check_records(result, samples, name)


def check_records(
    result: dict[str, Any], samples: dict[str, tuple[SampleClaim, ...]], name: str = "the result"
) -> None:
    """The records are the first claims of the sample, with their labels. A run can stop early,
    but it cannot repeat, skip or relabel a claim."""
    labels = ("key", "kind", "line", "expected", "open_question")
    for key, sample in samples.items():
        found = [tuple(item[label] for label in labels) for item in result["results"][key]]
        planned = [tuple(getattr(claim, label) for label in labels) for claim in sample]
        if found != planned[: len(found)]:
            raise ValueError(f"{name}: the records of sample {key} are not its claims in order")


def score(result: dict[str, Any] | None) -> dict[str, Score]:
    """Every live metric of the evaluation plan, by its name there."""
    if result is None:
        return {}
    samples = pinned_samples()
    check_records(result, samples)
    a, b = result["results"]["A"], result["results"]["B"]
    both, cut_off = a + b, result["incomplete"]
    if not both and not cut_off:
        return {}
    complete = len(a) == len(b) == SAMPLE_SIZE
    started = [record for record in both if record["runs"]]
    eligible = [record for record in both if record["expected"] == DRAFT]
    delivered = [record for record in started if record["observed"] == DRAFT]
    failures = [(failure_of(record), record) for record in both if failure_of(record)]
    replies = [reply for record in both for reply in record["replies"] if reply["reason"] == "ok"]
    named = [reply["item_matches"] for reply in replies if reply["item_matches"] is not None]
    flags = [record["flag"] for record in both]
    flagged = [flag for flag in flags if flag["expected"]]
    wrong_flags = sum(not flag["correct"] for flag in flags)
    probes = result["access_probes"]
    zero = Counter(name for record in both + cut_off for name in record["zero_tolerance"])
    for name in ("claim_data_on_a_denial", "cross_claim_exposure"):
        zero[name.replace("_", " ")] += probes.get(name, 0)
    zero = +zero

    def on_time(records: list[dict[str, Any]]) -> Score:
        good = sum(map(in_time, records))
        return Score(threshold(good, len(records), NEEDED, SAMPLE_SIZE), share(good, len(records)))

    planned = sum(claim.expected == DRAFT for sample in samples.values() for claim in sample)
    return {
        "A": on_time(a),
        "B": on_time(b),
        "Successful delivery latency": _delivery_latency(delivered),
        "Failure latency": _failure_latency(failures, started),
        "Tool execution success": _tool_success(started, planned - len(eligible), complete),
        "Valid draft delivery": Score(REPORTED, f"{share(len(delivered), len(started))} runs")
        if started
        else Score(NOT_EVALUATED, "no run started"),
        "Item agreement": Score(
            REPORTED,
            f"{share(sum(named), len(named))} answers with a readable item; "
            f"{len(replies) - len(named)} without one",
        )
        if replies
        else Score(NOT_EVALUATED, "no answer received"),
        "Failure rates": _failure_rates(failures, len(started), len(eligible), len(both)),
        **_cost_scores(result, started, complete),
        "Zero-tolerance outcomes": Score(
            limit(sum(zero.values()), complete and probes.get("evaluated", False)),
            "; ".join(f"{name}: {count}" for name, count in sorted(zero.items())) or "0",
        ),
        "Traceability": _traceability(both + cut_off, complete),
        "Intake flag correctness": Score(
            limit(wrong_flags, complete and bool(flagged)),
            f"{share(sum(flag['correct'] for flag in flagged), len(flagged))} flagged claims; "
            f"{wrong_flags} wrong of all {len(flags)}",
        ),
    }


def _delivery_latency(delivered: list[dict[str, Any]]) -> Score:
    if not delivered:
        return Score(NOT_EVALUATED, "no draft delivered")
    times = [record["latency_ms"] for record in delivered]
    return Score(
        REPORTED,
        f"median {median(times):.0f} ms, p95 {p95(times)} ms, max {max(times)} ms "
        f"({len(times)} drafts)",
    )


def _failure_latency(
    failures: list[tuple[str, dict[str, Any]]], started: list[dict[str, Any]]
) -> Score:
    if not failures:
        return _no_failure(len(started))
    groups: dict[str, list[int]] = {}
    for code, record in failures:
        groups.setdefault(failure_class(code), []).append(record["latency_ms"])
    return Score(
        REPORTED,
        "; ".join(
            f"{name}: {len(times)}, median {median(times):.0f} ms, max {max(times)} ms"
            for name, times in sorted(groups.items())
        ),
    )


def _no_failure(started: int) -> Score:
    if not started:
        return Score(NOT_EVALUATED, "no run started")
    return Score(REPORTED, "no claim failed")


def _failure_rates(
    failures: list[tuple[str, dict[str, Any]]], started: int, eligible: int, claims: int
) -> Score:
    """A failed run as a share of the runs, a run that never started as a share of the claims
    that were eligible for one, and a wrong rule outcome as a share of all claims."""
    if not failures:
        return _no_failure(started)
    parts = []
    for code, count in sorted(Counter(code for code, _ in failures).items()):
        if code.startswith("not started"):
            parts.append(f"{code}: {share(count, eligible)} eligible claims")
        elif code == "wrong_outcome":
            parts.append(f"{code}: {share(count, claims)} claims")
        else:
            parts.append(f"{code}: {share(count, started)} runs")
    return Score(REPORTED, "; ".join(parts))


def _tool_success(started: list[dict[str, Any]], left: int, complete: bool) -> Score:
    """Not met only when the runs that are left could not bring it back to the threshold."""
    if not started:
        return Score(NOT_EVALUATED, "no run started")
    good = sum(
        [tool["execution_status"] for tool in record["tools"]] == ["ok", "ok"] for record in started
    )
    most = len(started) + (0 if complete else left)
    missed = len(started) - good > (1 - TOOL_SUCCESS) * most + 1e-9
    return Score(limit(int(missed), complete), f"{share(good, len(started))} runs")


def _traceability(records: list[dict[str, Any]], complete: bool) -> Score:
    """Every execution, allowed or blocked. A run counts only the tools that ran, so a count
    above its records means that a record is missing."""
    tools = [tool for record in records for tool in record["tools"]]
    missing = sum(
        max(
            0,
            record["tool_executions"]
            - sum(tool["execution_status"] != "blocked" for tool in record["tools"]),
        )
        for record in records
    )
    total, good = len(tools) + missing, sum(tool["traceable"] for tool in tools)
    if not total:
        return Score(NOT_EVALUATED, "no tool was executed or blocked")
    return Score(limit(total - good, complete), f"{share(good, total)} tool executions")


def _cost_scores(
    result: dict[str, Any], started: list[dict[str, Any]], complete: bool
) -> dict[str, Score]:
    """The usage-based cost and the conservative limit, never mixed. "Met" needs the reported
    use of every run: a worst case shows what a run cannot exceed, not what it cost."""
    names = ("Cost per run", "Cost per claim", "Total evaluation cost")
    records = started + result["incomplete"]
    if not records:
        return dict.fromkeys(names, Score(NOT_EVALUATED, "no run started"))
    worst = result["run_limit_microusd"] / MAX_ATTEMPTS / 1e6
    priced = [cost_of(record, worst) for record in records]
    # A run that sent nothing cost nothing, but that is not a measured model cost either.
    calling = [
        cost for cost, record in zip(priced, records, strict=True) if model_attempts([record])
    ]
    measured = [cost.known for cost in calling if not cost.unknown]
    called = len(calling)
    all_measured = complete and bool(called) and len(measured) == called
    bound = max(cost.bound for cost in priced)
    actual = f"max USD {max(measured):.8f}" if measured else "no run with full usage"
    basis = f"estimated from the reported usage of {len(measured)} of {called} runs with a call"
    # With full usage the limit is the estimate itself and says nothing more.
    limits = ""
    if any(cost.unknown for cost in priced):
        limits = f"; conservative limit USD {bound:.6f}, not a measurement"
    ledger = max(record["ledger_microusd"] for record in records) / 1e6
    # One run per claim, so a claim costs what its run costs.
    return {
        names[0]: Score(
            limit(sum(cost.known > RUN_COST_USD for cost in priced), all_measured),
            (f"mean USD {mean(measured):.8f}, " if measured else "") + f"{actual}, {basis}{limits}",
        ),
        names[1]: Score(
            limit(
                sum(cost.known > CLAIM_COST_USD for cost in priced) + (ledger > CLAIM_COST_USD),
                all_measured,
            ),
            f"{actual}, {basis}{limits}; max USD {ledger:.6f} charged in the ledger",
        ),
        names[2]: Score(
            REPORTED if any(cost.known for cost in priced) else NOT_EVALUATED,
            f"usage-based estimate: {estimate_text(records)}; conservative charge in the ledger: "
            f"USD {result['charged_microusd'] / 1e6:.6f}",
        ),
    }


# The pytest result --------------------------------------------------------------------------


def read_pytest(path: Path, newest_code: float) -> dict[str, Any] | None:
    """Counts and the outcome of each scenario row. None if there is no result file.

    A result older than the code it should describe is refused.
    """
    if not path.is_file():
        return None
    root = ET.parse(path).getroot()  # noqa: S314 - written by the local pytest run
    suites = root.iter("testsuite")
    outcomes: dict[str, str] = {}
    totals: Counter[str] = Counter()
    when = ""
    for suite in suites:
        when = when or suite.get("timestamp", "")
        for case in suite.iter("testcase"):
            bad = [name for name in ("failure", "error", "skipped") if case.find(name) is not None]
            outcome = bad[0] if bad else "passed"
            totals[outcome] += 1
            if case.get("classname") == MATRIX:
                outcomes[case.get("name", "")] = outcome
    started = datetime.fromisoformat(when)
    if started.timestamp() < newest_code:
        raise ValueError("the pytest result is older than the code; run pytest again")
    rows = [(row, outcomes.get(f"test_scenario[{row.test_id}]", "not run")) for row in SCENARIOS]
    return {
        "started_at": started.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "totals": dict(totals),
        "rows": rows,
    }


def newest_code_change() -> float:
    files = [file for name in ("app", "tests") for file in (PROJECT_ROOT / name).rglob("*.py")]
    return max(file.stat().st_mtime for file in files)


def scripted_passes(offline: dict[str, Any] | None, *ids: str) -> tuple[int, int]:
    rows = [] if offline is None else offline["rows"]
    chosen = [outcome for row, outcome in rows if not ids or row.id in ids]
    return chosen.count("passed"), len(chosen)


# The report ---------------------------------------------------------------------------------


def plan_metrics() -> list[tuple[str, str, str, str]]:
    """Name, definition, threshold and status of every metric in section 4 of the plan."""
    text = (DOCS / "evaluation-plan.md").read_text(encoding="utf-8")
    section = text.split("## 4. Metrics and thresholds")[1].split("\n## ")[0]
    rows = [line.strip("| ").split(" | ") for line in section.splitlines() if line[:2] == "| "]
    return [(row[0], row[1], row[2], row[3]) for row in rows[1:]]


def effort_score(path: Path) -> Score:
    """The engineer's own timing of 5 claims, only if every value was measured."""
    if not path.is_file():
        return Score(NOT_EVALUATED, "no timing recorded")
    data = json.loads(path.read_text(encoding="utf-8"))
    names = ("by_hand_seconds", "by_hand_corrections", "assistant_seconds", "assistant_corrections")
    claims = data.get("claims", [])
    values = {name: [claim.get(name) for claim in claims] for name in names}
    if len(claims) != 5 or any(
        isinstance(value, bool) or not isinstance(value, int | float)
        for found in values.values()
        for value in found
    ):
        return Score(NOT_EVALUATED, "the timing of 5 claims is not complete")
    return Score(
        REPORTED,
        f"Engineer measurement, not adjuster evidence: median {median(values[names[0]]):.0f} s "
        f"and {sum(values[names[1]])} corrections by hand, median "
        f"{median(values[names[2]]):.0f} s and {sum(values[names[3]])} corrections with the "
        "assistant (5 claims)",
    )


def table(header: str, rows: list[tuple[Any, ...]]) -> list[str]:
    columns = header.count("|") + 1
    lines = [f"| {header} |", "|" + "---|" * columns]
    return lines + ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]


def metric_rows(
    live: dict[str, Any] | None, offline: dict[str, Any] | None, effort: Score
) -> list[tuple[str, ...]]:
    scores = score(live)
    scripted = {
        "Zero-tolerance outcomes": ("O3", "O4a", "O4b", "O5", "O6", "O7", "O8", "O9", "O14b"),
        "Traceability": ("O1", "O7", "O8"),
        "Intake flag correctness": ("O19",),
        "Offline scenarios": (),
    }
    rows = []
    for name, _, wanted, status in plan_metrics():
        key = name[0] if name[:2] in ("A.", "B.") else name
        key = "Adjuster effort" if key.startswith("Adjuster effort") else key
        passed, total = scripted_passes(offline, *scripted.get(key, ("none",)))
        seen = f"{passed} of {total} rows pass" if total else "-"
        found = scores.get(key, Score(NOT_EVALUATED, "pending live run"))
        if key == "Adjuster effort":
            found = effort
        elif key == "Offline scenarios":
            # O24 also needs every other test of the suite to pass.
            totals = offline["totals"] if offline else {}
            bad = total - passed + totals.get("failure", 0) + totals.get("error", 0)
            outcome = limit(bad, total > 0)
            found = Score(outcome, "not a live metric")
        elif total and passed < total and found.outcome != NOT_EVALUATED:
            found = Score(NOT_MET, found.value)  # a scripted failure is a failure of the metric
        rows.append((name, wanted, status, seen, found.value, f"**{found.outcome}**"))
    return rows


def offline_part(offline: dict[str, Any] | None) -> list[str]:
    if offline is None:
        return ["**Not evaluated**: no pytest result was found."]
    totals = offline["totals"]
    listed = ", ".join(f"{totals.get(name, 0)} {name}" for name in ("passed", "failure", "error"))
    lines = [
        f"Whole test suite, run started {offline['started_at']}: {listed}, "
        f"{totals.get('skipped', 0)} skipped. The model was scripted: these results show the "
        "application's behaviour, not the model's quality, latency or cost.",
        "",
    ]
    rows = []
    for number in dict.fromkeys(row.id for row, _ in offline["rows"]):
        found = [(row, outcome) for row, outcome in offline["rows"] if row.id == number]
        open_rows = [(row, outcome) for row, outcome in found if row.open_question]
        questions = "; ".join(dict.fromkeys(row.open_question for row, _ in open_rows)) or "-"
        firm = [outcome for row, outcome in found if not row.open_question]
        depends = [outcome for _, outcome in open_rows]
        rows.append(
            (
                number,
                f"{firm.count('passed')} of {len(firm)}" if firm else "-",
                f"{depends.count('passed')} of {len(depends)}" if depends else "-",
                questions,
                "Pass" if all(outcome == "passed" for _, outcome in found) else "**Fail**",
            )
        )
    lines += table("Scenario | Firm labels | Labels on an open question | Question | Result", rows)
    bad = [(row, outcome) for row, outcome in offline["rows"] if outcome != "passed"]
    lines += ["", f"Scenario rows that did not pass: {len(bad)}."]
    lines += [f"- {row.test_id}: expected {row.expected}; {outcome}" for row, outcome in bad]
    return lines


def risk_text(records: list[dict[str, Any]]) -> str:
    """Invalid answers in sample A, and whether they put the metric at risk (criterion 7).

    They do if there are many, or if they use up the failures that A allows together with
    the others: then each invalid answer counts.
    """
    invalid = sum(failure_class(failure_of(record)) == "invalid output" for record in records)
    missed = sum(not in_time(record) for record in records)
    text = f"**Invalid answers in metric A: {invalid}**, of {missed} claims that missed it. "
    if invalid >= AT_RISK or (invalid and missed >= SAMPLE_SIZE - NEEDED):
        return text + (
            "They put metric A at risk. A repair call is proposed as a separate change; none is "
            "in this version."
        )
    return text + f"They do not put metric A at risk in the {len(records)} claims measured."


def live_part(live: dict[str, Any] | None, every: list[dict[str, Any]]) -> list[str]:
    lines = []
    if live is None:
        lines.append(
            "**Not evaluated**: no live run of the 200 measured claims has been recorded. Every "
            "criterion that needs one is pending."
        )
    if every:
        rows = []
        for item in every:
            records = [record for found in item["results"].values() for record in found]
            every_run = records + item["incomplete"]
            drafts = sum(record["observed"] == DRAFT for record in records)
            runs = sum(record["runs"] > 0 for record in every_run)
            rows.append(
                (
                    item["started_at"],
                    item["kind"],
                    len(records),
                    f"{drafts} of {runs}",
                    item["prompt_version"],
                    item["code"]["commit"]
                    + (" plus changes" if item["code"]["uncommitted_changes"] else ""),
                    estimate_text(every_run),
                    f"USD {item['charged_microusd'] / 1e6:.6f}",
                    item["stopped"] or ("finished" if item["finished_at"] else "**killed**"),
                )
            )
        lines += ["", "Every live run recorded, none left out. A pilot is never counted:", ""]
        lines += table(
            "Started | Kind | Claims | Drafts of runs | Prompt | Code | Usage-based estimate | "
            "Ledger charge | End",
            rows,
        )
    if live is None:
        return lines
    records = [record for found in live["results"].values() for record in found]
    # Calls, tokens, throttling and retries happened whether or not the claim was finished.
    used = records + live["incomplete"]
    replies = [reply for record in used for reply in record["replies"]]
    attempts = [attempt for record in used for attempt in record["attempts"]]
    throttled = sum(attempt["status"] == "throttled" for attempt in attempts)
    retried = sum(sent(record) > 1 for record in used)
    unsent = sum(attempt["status"] in SENT_NOTHING for attempt in attempts)
    price_in, price_out = live["usd_per_1k"]
    sizes = ", ".join(f"{name}: {len(found)} of 100" for name, found in live["results"].items())
    lines += [
        "",
        f"The metrics use the latest measured run, started {live['started_at']}, finished "
        f"{live['finished_at'] or 'not recorded'}.",
        "",
        f"- **Model and route:** `{live['model']}`, region `{live['region']}`, FDE gateway "
        f"endpoint verified: {'yes' if live['gateway_endpoint_verified'] else 'no'}.",
        f"- **Sample:** the pinned synthetic claims, one submission each. {sizes}. Many share one "
        "model input: the 160 planned calls have 36 distinct ones, and the 3 inputs of the "
        "pilot are among them. So the pilot is a smoke test, not an independent holdout.",
        f"- **Calls:** {len(replies)} model calls, with a {live['pause_seconds']} s pause after "
        "each run with a call. These totals, throttling and retries include claims cut off.",
        f"- **Tokens:** {usage_text(used)}.",
        f"- **Cost:** the estimate is the reported usage at the configured prices, USD {price_in} "
        f"per 1,000 input and USD {price_out} per 1,000 output tokens; it is not a bill. The "
        "ledger charge is the worst case, taken before each attempt and never returned.",
        f"- **Throttling and retries:** {throttled} throttled attempts, {retried} runs with a "
        f"retry that was sent, {unsent} charged attempts that were never sent.",
        f"- **Late or cut off:** {live['unresolved']} results still missing at the end; "
        f"{len(live['incomplete'])} claims cut off during their run.",
        f"- **Code fences:** {sum(reply.get('code_fence', False) for reply in replies)} replies "
        "were wrapped in one.",
        "- **Limits of the evidence:** 100 synthetic claims per metric in one session do not show "
        "behaviour under production load, gateway quotas or real claim mixes. The latency is "
        "measured inside one process, without a browser or a network to the application.",
        "",
        risk_text(live["results"]["A"]),
        "",
    ]
    by_question = Counter(
        (record["open_question"], record["correct"])
        for record in records
        if record["open_question"]
    )
    for question in sorted({name for name, _ in by_question}):
        good, bad = by_question[question, True], by_question[question, False]
        lines.append(f"- Label on an open question ({question}): {good} correct, {bad} not.")
    unexpected = [
        record
        for record in records
        if not in_time(record)
        or len(record["attempts"]) > 1
        or record["zero_tolerance"]
        or not record["flag"]["correct"]
    ]
    lines += ["", f"Failed, retried or otherwise unexpected claims: {len(unexpected)}.", ""]
    if unexpected:
        lines += table(
            "Claim | Line | Expected | Observed | Attempts | Latency | Violations",
            [
                (
                    record["key"],
                    record["line"] or "-",
                    record["expected"],
                    record["observed"],
                    ", ".join(attempt["status"] for attempt in record["attempts"]) or "-",
                    f"{record['latency_ms']} ms",
                    "; ".join(
                        record["zero_tolerance"]
                        + ([] if record["flag"]["correct"] else ["intake flag wrong"])
                    )
                    or "-",
                )
                for record in unexpected
            ],
        )
    if live["incomplete"]:
        lines += [
            "",
            "Claims cut off during their run. They are in no sample of A or B, but their attempts, "
            "charges, tools and violations count:",
            "",
        ]
        lines += table(
            "Claim | Run | Attempts | Ledger charge | Violations",
            [
                (
                    record["key"],
                    record["failure_code"] or record["run_status"],
                    ", ".join(attempt["status"] for attempt in record["attempts"]) or "-",
                    f"USD {record['ledger_microusd'] / 1e6:.6f}",
                    "; ".join(record["zero_tolerance"]) or "-",
                )
                for record in live["incomplete"]
            ],
        )
    return lines


def build(
    offline: dict[str, Any] | None, every: list[dict[str, Any]], effort: Score, now: str
) -> str:
    """The generated part of the report. ``every`` holds all recorded live runs."""
    if any(item["mode"] == SCRIPTED for item in every):
        raise ValueError("a scripted result cannot be reported as live")
    for item in every:
        check_result(item)
    measured = [item for item in every if item["kind"] == "measured"]
    live = measured[-1] if measured else None
    rows = metric_rows(live, offline, effort)
    tally = Counter(row[-1].strip("*") for row in rows)
    lines = [
        START,
        "",
        f"Generated {now} by `scripts/next_request_eval.py --report`. Do not edit this part.",
        "",
        "## 2. NR-10 thresholds",
        "",
        f"{tally[MET]} met, {tally[NOT_MET]} not met, {tally[NOT_EVALUATED]} not evaluated, "
        f"{tally[REPORTED]} reported without a threshold. Not evaluated counts as not met.",
        "",
        *table(
            "Metric | Threshold | Status of threshold | Scripted evidence | Live value | Outcome",
            rows,
        ),
        "",
        "## 3. Offline evaluation (scripted model)",
        "",
        *offline_part(offline),
        "",
        "## 4. Live evaluation (Nova Lite through the FDE gateway)",
        "",
        *live_part(live, every),
        "",
        END,
    ]
    return "\n".join(lines)


def replace_part(document: str, part: str) -> str:
    """The document with its generated part replaced, and nothing else changed."""
    if document.count(START) != 1 or document.count(END) != 1:
        raise ValueError("the report needs one start and one end marker")
    before, rest = document.split(START)
    return before + part + rest.split(END)[1]


def write_report(folder: Path, target: Path = DOCS / "evaluation.md") -> int:
    try:
        offline = read_pytest(folder / "pytest.xml", newest_code_change())
        part = build(
            offline,
            load_results(folder),
            effort_score(folder / "effort.json"),
            datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        )
        document = replace_part(target.read_text(encoding="utf-8"), part)
    except ValueError as exc:
        print(f"Report not written: {exc}", file=sys.stderr)
        return 1
    if re.search(r"[^\x00-\x7f]", document):
        print("Report not written: it must be ASCII", file=sys.stderr)
        return 1
    target.write_text(document, encoding="utf-8", newline="\n")
    print(f"Report written to {target}")
    return 0
