"""Policy passage ingestion (T2 AC7, AC12). Dry run by default; live calls need a flag.

Usage:
    uv run python -m scripts.policy_ingest                # dry run: no client, no call
    uv run python -m scripts.policy_ingest --check        # live: one synthetic string
    uv run python -m scripts.policy_ingest --live         # live: corpus + eval questions

The same command serves the first load and every later document addition: it loads and
validates every document in the folder, chunks it (T1), sanitizes each passage through
the shared privacy boundary, embeds only texts whose hash is not cached, writes each
vector as soon as it arrives (an interrupted run resumes), verifies the index can be
built from the cache, prunes vectors no active passage uses (only after a complete
pass; evaluation vectors are kept) and regenerates the missing-documents report.

Dry run writes every outgoing payload to .local/policy-ingest/dry-run/ for review and
fails if any known policyholder name, address or reference appears in one. Output never
contains passage text, only counts; the live record holds counts, tokens, latency and
failure reasons.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from app.config import FIXTURES_DIR, PROJECT_ROOT, Settings
from app.modernization.bedrock import (
    ACCESS_DENIED,
    MISSING_CREDENTIALS,
    NOT_CONFIGURED,
    THROTTLED,
    resolve_route,
)
from app.modernization.contracts import Embedder
from app.modernization.embeddings import build_embedder
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_privacy import PrivacyBoundary, default_boundary
from app.modernization.policy_retrieval import CACHE_KEY, INDEX_VERSION
from app.modernization.vector_cache import (
    CORPUS,
    EVAL,
    CacheKeyMismatchError,
    NotAVectorCacheError,
    VectorCache,
    text_hash,
)
from scripts.policy_missing_documents import POLARIS_DIR, build_report, read_polaris_terms

DEFAULT_OUT = PROJECT_ROOT / ".local" / "policy-ingest"
DEFAULT_CASES = PROJECT_ROOT / "training" / "evaluation" / "policy_cases.json"
CHECK_TEXT = "Synthetic access check: windstorm or hail deductible wording."
# Reasons that make every further call pointless: stop instead of retrying.
STOP_REASONS = frozenset({NOT_CONFIGURED, MISSING_CREDENTIALS, ACCESS_DENIED})
MAX_ATTEMPTS = 6
# Inputs in a row that fail for the same reason (after their retries) before the run
# stops: a gateway that keeps failing should not be called for every remaining input.
STOP_AFTER_CONSECUTIVE = 5
BACKOFF_START_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0


@dataclass
class CorpusPlan:
    documents: int = 0
    passages: int = 0
    eligible: int = 0
    local_only: dict[str, int] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)  # hash -> sanitized text

    @property
    def unique_inputs(self) -> int:
        return len(self.texts)


@dataclass
class QuestionPlan:
    cases: int = 0
    blocked: dict[str, int] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)  # hash -> sanitized text
    case_hashes: dict[str, str] = field(default_factory=dict)  # case id -> hash


@dataclass
class EmbedStats:
    cache_hits: int = 0
    embedded: int = 0
    tokens: int = 0
    failures: dict[str, int] = field(default_factory=dict)
    retries: int = 0
    stopped: str = ""
    # One entry per successful live call, keyed by the input hash. Cached inputs and
    # duplicate questions add no entry, so one real call is counted once.
    latencies_ms: dict[str, float] = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        return not self.failures and not self.stopped


class InputError(ValueError):
    """The run's inputs are missing or unusable; nothing is reset, sent or pruned."""


Journal = Callable[[dict], None]


def jsonl_journal(path: Path, run_id: str) -> Journal:
    """Append one metadata line per call attempt, flushed at once (F04).

    Lines hold the input hash, owner, outcome, tokens and latency, never text, so the
    live measurements survive an interrupted run.
    """
    path.parent.mkdir(parents=True, exist_ok=True)

    def write(entry: dict) -> None:
        line = json.dumps({"run": run_id, "at": datetime.now(UTC).isoformat(), **entry})
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()

    return write


def plan_corpus(catalog: PolicyCatalog, boundary: PrivacyBoundary) -> CorpusPlan:
    plan = CorpusPlan(documents=len(catalog.documents))
    reasons: Counter[str] = Counter()
    for document in catalog.documents.values():
        for passage in document.passages:
            plan.passages += 1
            outbound = boundary.passage_input(passage)
            if outbound.text is None:
                reasons[outbound.reason] += 1
                continue
            plan.eligible += 1
            plan.texts[text_hash(outbound.text)] = outbound.text
    plan.local_only = dict(sorted(reasons.items()))
    return plan


def plan_questions(cases: list[dict], boundary: PrivacyBoundary) -> QuestionPlan:
    plan = QuestionPlan(cases=len(cases))
    reasons: Counter[str] = Counter()
    for case in cases:
        outbound = boundary.question_input(str(case.get("question", "")))
        if outbound.text is None:
            reasons[outbound.reason] += 1
            continue
        digest = text_hash(outbound.text)
        plan.texts[digest] = outbound.text
        plan.case_hashes[str(case["id"])] = digest
    plan.blocked = dict(sorted(reasons.items()))
    return plan


def load_cases(path: Path) -> list[dict]:
    """The evaluation cases; InputError when the file is missing, unreadable or empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError("evaluation cases file is missing or not valid JSON") from exc
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise InputError("evaluation cases file holds no cases")
    if any(not isinstance(c, dict) or not c.get("id") or not c.get("question") for c in cases):
        raise InputError("an evaluation case has no id or question")
    return cases


def preflight(catalog: PolicyCatalog, boundary: PrivacyBoundary) -> list[str]:
    """Problems that make a run unsafe or meaningless (F03, F07). Empty means go."""
    problems = []
    if not catalog.documents:
        problems.append("the policy document folder is missing or holds no valid document")
    if not boundary.identities.complete:
        problems.append(
            "policyholder identities are incomplete (Polaris extracts missing or unreadable); "
            "questions would stay local and evaluation vectors would be missing"
        )
    return problems


def plan_problems(questions: QuestionPlan) -> list[str]:
    """F03: an evaluation plan with no embeddable question is not a complete pass.

    Without this, an empty plan has "0 missing", counts as complete and would prune
    every stored evaluation vector. Questions the boundary keeps local are reported
    by reason in the plan and the live record.
    """
    if questions.cases and not questions.texts:
        return [
            "no evaluation question can be embedded: the privacy boundary keeps all "
            f"{questions.cases} local ({questions.blocked})"
        ]
    return []


def case_latencies(stats: EmbedStats, case_hashes: dict[str, str]) -> dict[str, float]:
    """Each case's measured latency; cases sharing an input share its one measurement."""
    return {
        case: stats.latencies_ms[digest]
        for case, digest in sorted(case_hashes.items())
        if digest in stats.latencies_ms
    }


def embed_missing(
    texts: dict[str, str],
    cache: VectorCache,
    embedder: Embedder,
    owner: str,
    *,
    labels: dict[str, str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.perf_counter,
    journal: Journal | None = None,
    stats: EmbedStats | None = None,
) -> EmbedStats:
    """Embed every text whose hash is not cached; store each vector immediately.

    Pass ``stats`` to have it filled in place, so the counts survive an interruption.
    """
    stats = stats if stats is not None else EmbedStats()
    cached = cache.get_many(texts)
    stats.cache_hits = len(cached)
    cache.add_refs(cached, owner)
    cases_for: dict[str, list[str]] = {}
    for label, digest in (labels or {}).items():
        cases_for.setdefault(digest, []).append(label)
    streak_reason, streak = "", 0
    for digest in sorted(set(texts) - set(cached)):
        delay = BACKOFF_START_SECONDS
        for attempt in range(1, MAX_ATTEMPTS + 1):
            started = clock()
            result = embedder.embed(texts[digest])
            elapsed_ms = round((clock() - started) * 1000, 1)
            if journal is not None:
                journal(
                    {
                        "owner": owner,
                        "hash": digest,
                        "cases": sorted(cases_for.get(digest, [])),
                        "attempt": attempt,
                        "outcome": result.fallback_reason if result.fallback_used else "ok",
                        "tokens": result.input_units,
                        "latency_ms": elapsed_ms,
                    }
                )
            if not result.fallback_used:
                cache.put(digest, result.vector, result.input_units, owner)
                stats.embedded += 1
                stats.tokens += result.input_units
                if digest in cases_for:
                    stats.latencies_ms[digest] = elapsed_ms
                streak_reason, streak = "", 0
                break
            reason = result.fallback_reason or "unknown"
            if reason in STOP_REASONS:
                stats.stopped = reason
                return stats
            if reason == THROTTLED and attempt < MAX_ATTEMPTS:
                stats.retries += 1
                sleep(delay)
                delay = min(delay * 2, BACKOFF_CAP_SECONDS)
                continue
            stats.failures[reason] = stats.failures.get(reason, 0) + 1
            streak = streak + 1 if reason == streak_reason else 1
            streak_reason = reason
            if streak >= STOP_AFTER_CONSECUTIVE:
                stats.stopped = f"consecutive_{reason}"
                return stats
            break
    return stats


def missing_after(texts: dict[str, str], cache: VectorCache) -> int:
    """How many texts still have no valid vector: the index completeness check."""
    return len(set(texts) - set(cache.get_many(texts)))


def build_boundary(catalog: PolicyCatalog) -> PrivacyBoundary:
    return default_boundary(catalog, FIXTURES_DIR / "polaris")


def leak_check(texts: list[str], boundary: PrivacyBoundary) -> int:
    """Independent check: known names, addresses and references must not be in payloads."""
    values = [v.lower() for v in (*boundary.identities.names, *boundary.identities.addresses)]
    values += [a.split(",", 1)[0].strip().lower() for a in boundary.identities.addresses]
    leaks = 0
    for text in texts:
        lowered = text.lower()
        if any(value and value in lowered for value in values):
            leaks += 1
        elif not boundary.is_clean(text):
            leaks += 1
    return leaks


def _estimated_tokens(texts: dict[str, str]) -> int:
    # Rough estimate for planning only (about 4 characters per token); measured in --live.
    return sum(max(1, len(t) // 4) for t in texts.values())


def _print_plan(corpus: CorpusPlan, questions: QuestionPlan, cache: VectorCache | None) -> None:
    print(f"Cache key: {json.dumps(CACHE_KEY.as_dict())}")
    print(f"Documents: {corpus.documents}  passages: {corpus.passages}")
    print(f"Eligible for embedding: {corpus.eligible}  local-only: {corpus.local_only}")
    print(f"Unique corpus inputs after deduplication: {corpus.unique_inputs}")
    print(
        f"Evaluation questions: {questions.cases}  unique inputs: {len(questions.texts)}  "
        f"kept local (privacy): {questions.blocked}"
    )
    if cache is not None:
        print(
            f"Already cached: corpus {len(cache.get_many(corpus.texts))}, "
            f"questions {len(cache.get_many(questions.texts))}"
        )
    all_texts = {**corpus.texts, **questions.texts}
    print(f"Estimated input tokens if nothing is cached: ~{_estimated_tokens(all_texts)}")


def open_cache(path: Path, *, reset: bool) -> VectorCache | None:
    try:
        return VectorCache.reset(path, CACHE_KEY) if reset else VectorCache(path, CACHE_KEY)
    except NotAVectorCacheError as exc:
        print(f"Cache path refused: {exc}. Nothing was deleted.", file=sys.stderr)
        return None
    except CacheKeyMismatchError as exc:
        print(f"Cache rejected: {exc}. Rerun with --reset-cache to rebuild it.", file=sys.stderr)
        return None


def _inputs(settings: Settings, cases_path: Path):
    """Catalog, boundary, cases and every problem found, checked before anything else."""
    catalog = PolicyCatalog.load(settings.policy_documents_dir)
    boundary = build_boundary(catalog)
    problems = preflight(catalog, boundary)
    cases: list[dict] = []
    try:
        cases = load_cases(cases_path)
    except InputError as exc:
        problems.append(str(exc))
    return catalog, boundary, cases, problems


def _print_problems(problems: list[str]) -> None:
    for problem in problems:
        print(f"NOT READY: {problem}", file=sys.stderr)


def dry_run(settings: Settings, out_dir: Path, cases_path: Path) -> int:
    catalog, boundary, cases, problems = _inputs(settings, cases_path)
    corpus = plan_corpus(catalog, boundary)
    questions = plan_questions(cases, boundary)
    problems += plan_problems(questions)
    cache = None
    if settings.policy_vector_cache_path.exists():
        cache = open_cache(settings.policy_vector_cache_path, reset=False)
    _print_plan(corpus, questions, cache)

    target = out_dir / "dry-run"
    target.mkdir(parents=True, exist_ok=True)
    for name, texts in (
        ("corpus-payloads.txt", corpus.texts),
        ("question-payloads.txt", questions.texts),
    ):
        lines = [f"{digest}\t{json.dumps(text)}" for digest, text in sorted(texts.items())]
        (target / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    leaks = leak_check([*corpus.texts.values(), *questions.texts.values()], boundary)
    print(f"Payloads with a known name, address or reference: {leaks}")

    route = resolve_route(settings, require_gateway=True)
    if route.error:
        print(f"Gateway route: not usable ({route.error}); set FDE_GATEWAY_BASE_URL (https).")
    else:
        print(f"Gateway route: {urlsplit(route.endpoint_url or '').hostname} (path /bedrock)")
    print(f"\nPayloads written to {target}. Review them before any live run.")
    _print_problems(problems)
    return 1 if leaks or problems else 0


def access_check(settings: Settings) -> int:
    catalog = PolicyCatalog.load(settings.policy_documents_dir)
    boundary = build_boundary(catalog)
    embedder = build_embedder(settings, outbound_check=boundary.is_clean)
    started = time.perf_counter()
    result = embedder.embed(CHECK_TEXT)
    latency_ms = round((time.perf_counter() - started) * 1000)
    print(
        f"model={result.model} outcome={'fallback' if result.fallback_used else 'ok'} "
        f"reason={result.fallback_reason or '-'} dimensions={len(result.vector)} "
        f"tokens={result.input_units} latency_ms={latency_ms}"
    )
    return 1 if result.fallback_used else 0


def live_run(
    settings: Settings,
    out_dir: Path,
    cases_path: Path,
    *,
    reset: bool,
    usd_per_1k: float | None,
    as_of: date,
    embedder: Embedder | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    started = time.perf_counter()
    # Every input is checked before the cache is opened or reset (F03).
    catalog, boundary, cases, problems = _inputs(settings, cases_path)
    if problems:
        _print_problems(problems)
        print("Nothing was reset, sent or pruned.", file=sys.stderr)
        return 2
    corpus = plan_corpus(catalog, boundary)
    questions = plan_questions(cases, boundary)
    if plan_problems(questions):
        _print_problems(plan_problems(questions))
        print("Nothing was reset, sent or pruned.", file=sys.stderr)
        return 2
    if leak_check([*corpus.texts.values(), *questions.texts.values()], boundary):
        print("A payload failed the leak check; nothing was sent.", file=sys.stderr)
        return 1
    cache = open_cache(settings.policy_vector_cache_path, reset=reset)
    if cache is None:
        return 2
    embedder = embedder or build_embedder(settings, outbound_check=boundary.is_clean)

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    journal = jsonl_journal(out_dir / "live-journal.jsonl", run_id)
    corpus_stats, question_stats = EmbedStats(), EmbedStats()
    questions_ran = finished = False
    try:
        embed_missing(
            corpus.texts, cache, embedder, CORPUS, sleep=sleep, journal=journal, stats=corpus_stats
        )
        if not corpus_stats.stopped:
            questions_ran = True
            embed_missing(
                questions.texts,
                cache,
                embedder,
                EVAL,
                labels=questions.case_hashes,
                sleep=sleep,
                journal=journal,
                stats=question_stats,
            )
        finished = True
    finally:
        # Written even when interrupted; pruning happens only after both phases ran
        # to the end and every vector of that phase is present (F03).
        corpus_missing = missing_after(corpus.texts, cache)
        question_missing = missing_after(questions.texts, cache)
        removed = 0
        # P08: nothing is pruned unless both phases finished complete, as documented.
        both_complete = (
            finished
            and questions_ran
            and corpus_stats.complete
            and question_stats.complete
            and corpus_missing == 0
            and question_missing == 0
        )
        if both_complete:
            removed += cache.retain(corpus.texts, CORPUS)
            removed += cache.retain(questions.texts, EVAL)
        path = _write_record(
            out_dir,
            run_id,
            started=started,
            interrupted=not finished,
            corpus=corpus,
            questions=questions,
            corpus_stats=corpus_stats,
            question_stats=question_stats,
            questions_ran=questions_ran,
            corpus_missing=corpus_missing,
            question_missing=question_missing,
            removed=removed,
            usd_per_1k=usd_per_1k,
        )
    report_path = _write_report(out_dir, catalog, as_of)
    print(f"Live record: {path}\nMissing-documents report: {report_path}")
    done = corpus_missing == 0 and question_missing == 0
    print("Index complete." if done else "Index INCOMPLETE: rerun to resume.")
    if questions.blocked:
        kept = sum(questions.blocked.values())
        print(f"Evaluation questions kept local (keyword search only): {kept} {questions.blocked}")
    return 0 if done else 1


def _write_report(out_dir: Path, catalog: PolicyCatalog, as_of: date) -> Path:
    report_path = out_dir / "missing-documents.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        build_report(catalog, _claims(), read_polaris_terms(POLARIS_DIR), as_of),
        encoding="utf-8",
        newline="\n",
    )
    return report_path


def _write_record(
    out_dir: Path,
    run_id: str,
    *,
    started: float,
    interrupted: bool,
    corpus: CorpusPlan,
    questions: QuestionPlan,
    corpus_stats: EmbedStats,
    question_stats: EmbedStats,
    questions_ran: bool,
    corpus_missing: int,
    question_missing: int,
    removed: int,
    usd_per_1k: float | None,
) -> Path:
    latencies = list(question_stats.latencies_ms.values())
    tokens = corpus_stats.tokens + question_stats.tokens
    record = {
        "run_id": run_id,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "interrupted": interrupted,
        "questions_phase_ran": questions_ran,
        "journal": str(out_dir / "live-journal.jsonl"),
        "cache_key": CACHE_KEY.as_dict(),
        "index_version": INDEX_VERSION,
        "documents": corpus.documents,
        "passages": corpus.passages,
        "eligible_passages": corpus.eligible,
        "local_only_passages": corpus.local_only,
        "unique_corpus_inputs": corpus.unique_inputs,
        "corpus": _stats(corpus_stats),
        "corpus_missing_after_run": corpus_missing,
        "evaluation_questions": questions.cases,
        "evaluation_kept_local": questions.blocked,
        "unique_question_inputs": len(questions.texts),
        "questions": _stats(question_stats, ran=questions_ran),
        "questions_missing_after_run": question_missing,
        "question_latency_ms": {
            # One entry per live call; cases sharing an input share that call's figure.
            "measured_live_calls": len(latencies),
            "median": statistics.median(latencies) if latencies else None,
            "slowest": max(latencies) if latencies else None,
            "per_case": case_latencies(question_stats, questions.case_hashes),
        },
        "measured_tokens": tokens,
        "estimated_cost_usd": (
            round(tokens / 1000 * usd_per_1k, 6) if usd_per_1k is not None else None
        ),
        "cost_note": "Estimate from measured tokens and the given price per 1,000 tokens.",
        "vectors_removed": removed,
        "duration_seconds": round(time.perf_counter() - started, 1),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"live-record-{run_id}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in record.items() if k != "question_latency_ms"}, indent=2))
    return path


def _stats(stats: EmbedStats, *, ran: bool = True) -> dict:
    data = asdict(stats)
    data.pop("latencies_ms")
    # P09: a phase that never ran is not complete, whatever its empty counters say.
    data["status"] = "ran" if ran else "not_run"
    data["complete"] = ran and stats.complete
    return data


def _claims() -> list[dict]:
    from app.seed import CLAIMS

    return CLAIMS


def _inside_local(path: Path) -> bool:
    try:
        path.resolve().relative_to((PROJECT_ROOT / ".local").resolve())
    except ValueError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Live: embed one synthetic string")
    mode.add_argument("--live", action="store_true", help="Live: embed corpus and questions")
    parser.add_argument("--reset-cache", action="store_true", help="With --live: start empty")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="Evaluation cases")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Folder under .local/")
    parser.add_argument("--usd-per-1k", type=float, default=None, help="Price for the estimate")
    parser.add_argument(
        "--as-of", type=date.fromisoformat, default=date.today(), help="Report date"
    )
    args = parser.parse_args(argv)
    if not _inside_local(args.out):
        print("--out must be inside .local/", file=sys.stderr)
        return 2
    settings = Settings.from_env()
    cache_path = settings.policy_vector_cache_path
    if not _inside_local(cache_path) or cache_path.suffix != ".sqlite3":
        print(
            "LOSS_DESK_POLICY_VECTOR_CACHE must be a .sqlite3 file inside .local/",
            file=sys.stderr,
        )
        return 2
    if args.check:
        return access_check(settings)
    if args.live:
        return live_run(
            settings,
            args.out,
            args.cases,
            reset=args.reset_cache,
            usd_per_1k=args.usd_per_1k,
            as_of=args.as_of,
        )
    return dry_run(settings, args.out, args.cases)


if __name__ == "__main__":
    raise SystemExit(main())
