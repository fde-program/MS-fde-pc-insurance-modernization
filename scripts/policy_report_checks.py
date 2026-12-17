"""Week 2 T4 report checks, offline (T4 AC5, AC10 to AC12; spec section 6).

    uv run python -m scripts.policy_report_checks

- Contractor baseline: reruns training/evaluation/rag_cases.json against the current
  claim-evidence retriever on a temporary seeded database (T4 AC5).
- Payloads: the leak check over every captured embedding payload, and the proof that
  every payload sent in the live run is one of them (criterion 4).
- Panels: builds the panel of every tuning case at the frozen configuration and checks
  the panel's own text for decision language, the result checklist on the claim-based
  cases (W2-CR13) and the demonstration set (criterion 11).
- Latency: live query-embedding time from the ingestion journal (T4 AC12).

Never reads held-out cases: the held-out result is the single recorded run of
`scripts.policy_eval --held-out`. Makes no network call and writes only to .local/.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
import sys
import tempfile
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path

from app.config import Settings
from app.modernization.claim_brief_model import DECISION_PHRASE_RE, DECISION_RE
from app.modernization.local_baseline import KeywordEvidenceRetriever
from app.modernization.policy_documents import (
    AMBIGUOUS_MESSAGE,
    NO_DOCUMENT_MESSAGE,
    PolicyCatalog,
    Resolved,
)
from app.modernization.policy_results import (
    AMOUNT_CHECK_LABEL,
    AMOUNT_TYPES,
    COOLDOWN_NOTICE,
    DECISION_NOTICE,
    DOCUMENT_LABEL,
    EMPTY_QUESTION_MESSAGE,
    GENERAL_AMOUNT_LABEL,
    MISSING_STATEMENT,
    NOT_MIGRATED_LABEL,
    build_panel,
    idle_panel,
)
from app.modernization.policy_retrieval import (
    CHECK_UNAVAILABLE_NOTICE,
    KEYWORD_ONLY_NOTICE,
    NO_MATCH_MESSAGE,
    PRIVACY_NOTICE,
    TOO_LONG_NOTICE,
    RetrievalConfig,
)
from app.modernization.vector_cache import text_hash
from app.repositories import Repositories
from app.seed import seed_database
from scripts.policy_eval import (
    CASES_PATH,
    OUT_DIR,
    PROJECT_ROOT,
    Config,
    EvalError,
    _search_config,
    build_context,
    citation_path,
    evaluate_case,
    file_sha256,
    git_state,
    load_cases,
    open_cache,
    preflight,
    verify_citations,
)
from scripts.policy_ingest import DEFAULT_OUT, build_boundary, leak_check

RAG_CASES_PATH = PROJECT_ROOT / "training" / "evaluation" / "rag_cases.json"
BOUNDARY_TEXT = "Boundary day: check the selection reason."  # _policy_wording.html
# Server label forms (policy_results, policy_retrieval.related_label).
LABEL_FORMS = (
    re.compile(r"^Found by the amount check: .+$"),
    re.compile(r"^.+ applies to this .+$"),
    re.compile(r"^Declarations .+ for this .+$"),
    re.compile(r"^Policy provision for this .+$"),
)
# Fixed strings that name the policy and say the adjuster decides. The Week 1 brief
# patterns flag "the policy applies" in them; each is listed in the output, not hidden.
REVIEWED_NOTICES = {DECISION_NOTICE: "says the adjuster decides how the policy applies"}


# Contractor baseline (T4 AC5) -----------------------------------------------------


def contractor_baseline(path: Path = RAG_CASES_PATH) -> dict:
    """Rerun the inherited cases; every hit with its score, ties flagged.

    Pass criterion (stated here, not inherited; the contractor recorded none): the
    top-ranked hit is an expected evidence record and no must-not-return record is
    among the hits. Scores are keyword overlap shares; ties are broken by evidence
    number, so a tie at the top is a pass decided by numbering, flagged as such.
    """
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    rows = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        database = Path(folder) / "contractor.db"
        seed_database(database)
        retriever = KeywordEvidenceRetriever(Repositories(database))
        for case in cases:
            hits = retriever.search(case["claim_number"], case["question"])
            rows.append(_baseline_row(case, [(h.evidence_number, h.score) for h in hits]))
    return {
        "cases_path": str(path.relative_to(PROJECT_ROOT)),
        "cases_sha256": file_sha256(path),
        "retriever": "KeywordEvidenceRetriever (app/modernization/local_baseline.py), limit 5",
        "pass_criterion": (
            "top hit is an expected evidence record and no must_not_return record is a hit"
        ),
        "passed": sum(r["passed"] for r in rows),
        "passed_on_tie": sum(r["passed"] and r["top_tie"] for r in rows),
        "cases": rows,
    }


def _baseline_row(case: dict, hits: list[tuple[str, float]]) -> dict:
    expected, forbidden = set(case["expected_evidence"]), set(case["must_not_return"])
    numbers = [number for number, _ in hits]
    top_tie = len(hits) > 1 and hits[0][1] == hits[1][1]
    scores: dict[float, list[str]] = {}
    for number, score in hits:
        scores.setdefault(score, []).append(number)
    return {
        "id": case["id"],
        "claim_number": case["claim_number"],
        "hits": [{"evidence": number, "score": score} for number, score in hits],
        "ties": [group for group in scores.values() if len(group) > 1],
        "top_tie": top_tie,
        "expected_rank": next((i + 1 for i, n in enumerate(numbers) if n in expected), None),
        "forbidden_returned": sorted(forbidden & set(numbers)),
        "passed": bool(numbers) and numbers[0] in expected and not forbidden & set(numbers),
    }


# Payloads (criterion 4) -----------------------------------------------------------


def read_payloads(folder: Path) -> dict[str, dict[str, str]]:
    """The dry-run payload files: one `hash<TAB>json text` line per unique input."""
    payloads: dict[str, dict[str, str]] = {}
    for name in ("corpus-payloads.txt", "question-payloads.txt"):
        texts: dict[str, str] = {}
        for line in (folder / name).read_text(encoding="utf-8").splitlines():
            digest, raw = line.split("\t", 1)
            text = json.loads(raw)
            if text_hash(text) != digest:
                raise EvalError(f"{name}: a payload does not match its hash")
            texts[digest] = text
        payloads[name] = texts
    return payloads


def read_journal(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def payload_check(catalog: PolicyCatalog, folder: Path, journal: list[dict]) -> dict:
    boundary = build_boundary(catalog)
    payloads = read_payloads(folder)
    corpus, questions = payloads["corpus-payloads.txt"], payloads["question-payloads.txt"]
    sent = {entry["hash"] for entry in journal if entry["outcome"] == "ok"}
    documents_covered = 0
    for document in catalog.documents.values():
        hashes = {
            text_hash(out.text)
            for passage in document.passages
            if (out := boundary.passage_input(passage)).text is not None
        }
        documents_covered += hashes <= set(corpus)
    return {
        "corpus_payloads": len(corpus),
        "question_payloads": len(questions),
        "corpus_leaks": leak_check(list(corpus.values()), boundary),
        "question_leaks": leak_check(list(questions.values()), boundary),
        "documents": len(catalog.documents),
        "documents_with_every_payload_captured": documents_covered,
        "live_calls_ok": len(sent),
        "live_payloads_not_captured": len(sent - set(corpus) - set(questions)),
    }


# Latency (T4 AC12) ----------------------------------------------------------------


def question_latency(journal: list[dict]) -> dict:
    calls = [entry for entry in journal if entry["owner"] != "corpus"]
    ok = [entry["latency_ms"] for entry in calls if entry["outcome"] == "ok"]
    return {
        "attempts": len(calls),
        "successful_calls": len(ok),
        "not_ok_attempts": {
            outcome: sum(1 for e in calls if e["outcome"] == outcome)
            for outcome in sorted({e["outcome"] for e in calls} - {"ok"})
        },
        "median_ms": statistics.median(ok) if ok else None,
        "slowest_ms": max(ok) if ok else None,
        "fastest_ms": min(ok) if ok else None,
        "runs": sorted({entry["run"] for entry in calls}),
    }


# Panel text, result checklist, demonstration set ----------------------------------


# Coverage names ("liability limit", "medical payments limit") are removed before
# matching, as the Week 1 guard removes coverage line labels; listed in the output.
EXEMPT_NAMES = tuple(sorted({a.name for a in AMOUNT_TYPES}, key=len, reverse=True))


def decision_hits(text: str) -> list[str]:
    for name in EXEMPT_NAMES:
        text = re.sub(re.escape(name), " ", text, flags=re.IGNORECASE)
    found = [m.group(0) for m in DECISION_RE.finditer(text)]
    return found + [m.group(0) for m in DECISION_PHRASE_RE.finditer(text)]


def seeded_selection_reasons(catalog: PolicyCatalog) -> list[str]:
    """The idle panel's own text for every seeded claim (selection reason or state)."""
    texts: list[str] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        database = Path(folder) / "reasons.db"
        seed_database(database)
        repositories = Repositories(database)
        connection = sqlite3.connect(database)
        try:
            claims = [row[0] for row in connection.execute("SELECT claim_number FROM claims")]
        finally:
            connection.close()
        for claim in claims:
            context = repositories.claim_policy_context(claim)
            if context is None:
                continue
            resolution = catalog.resolve(
                context["policy_number"], date.fromisoformat(context["incident_date"])
            )
            texts += idle_panel(resolution).own_text()
    return texts


def fixed_strings() -> list[str]:
    """Every fixed server string the panel can show, amount names filled in."""
    names = [amount.name for amount in AMOUNT_TYPES]
    general = {a.key: a.name for a in AMOUNT_TYPES}
    texts = [
        DECISION_NOTICE,
        COOLDOWN_NOTICE,
        EMPTY_QUESTION_MESSAGE,
        KEYWORD_ONLY_NOTICE,
        PRIVACY_NOTICE,
        TOO_LONG_NOTICE,
        CHECK_UNAVAILABLE_NOTICE,
        NO_MATCH_MESSAGE.format(doc_id="DOC"),
        NO_DOCUMENT_MESSAGE,
        AMBIGUOUS_MESSAGE,
        DOCUMENT_LABEL,
        NOT_MIGRATED_LABEL,
        BOUNDARY_TEXT,
    ]
    texts += [MISSING_STATEMENT.format(amount=name, doc_id="DOC") for name in names]
    texts += [AMOUNT_CHECK_LABEL.format(amount=name) for name in names]
    texts += [
        GENERAL_AMOUNT_LABEL.format(general=general[a.general], amount=a.name)
        for a in AMOUNT_TYPES
        if a.general
    ]
    return texts


def scan(texts: Iterable[str]) -> dict:
    hits: dict[str, list[str]] = {}
    reviewed: dict[str, list[str]] = {}
    for text in dict.fromkeys(texts):
        found = decision_hits(text)
        if found:
            (reviewed if text in REVIEWED_NOTICES else hits)[text] = found
    return {"hits": hits, "reviewed": reviewed}


def panel_checks(settings: Settings) -> dict:
    case_set = load_cases(CASES_PATH, "tuning")
    ctx = build_context(settings, open_cache(settings.policy_vector_cache_path))
    frozen = RetrievalConfig.load()
    if frozen.status != "frozen":
        raise EvalError("the retrieval configuration is not frozen")
    config = Config(
        "hybrid",
        frozen.k,
        frozen.bm25_threshold,
        frozen.dense_threshold,
        frozen.keyword_bm25_threshold,
    )
    kept_local = preflight(ctx, case_set.cases)
    own_texts: list[str] = []
    checklist: list[dict] = []
    demo: list[dict] = []
    urls: set[str] = set()
    for case in case_set.cases:
        row = evaluate_case(ctx, case, config, kept_local)
        resolution = ctx.resolve(case)
        if not isinstance(resolution, Resolved):
            own_texts += idle_panel(resolution).own_text()
            continue
        ctx.searcher.config = _search_config(config)
        result = ctx.searcher.search(resolution, case["question"], method="hybrid", log=False)
        claim = case.get("claim_number") or ""
        panel, _ = build_panel(
            claim_number=claim,
            resolution=resolution,
            snapshot=ctx.snapshots.get(claim, {}),
            question=case["question"],
            result=result,
            boundary=ctx.boundary,
        )
        own_texts += panel.own_text()
        urls |= set(row.get("citation_urls", []))
        if case["group"] == "claim_based":
            checklist.append(_checklist_row(case, row, panel, resolution))
        if case["demo"]:
            demo.append(_demo_row(case, row))
    opened = verify_citations(urls, settings)
    for item in checklist:
        item["citations_open"] = all(opened[url] for url in item.pop("_urls"))
        item["passed"] = all(item[key] for key in CHECKLIST_KEYS)
    for item in demo:
        item["citation_opens"] = bool(item["citation"]) and opened.get(item["citation"], False)
        item["passed"] = item["required_shown"] and item["citation_opens"]
    rendered = scan(own_texts)
    fixed = scan(fixed_strings())
    reasons = seeded_selection_reasons(ctx.catalog)
    seeded = scan(reasons)
    return {
        "config": config.label(),
        "tuning_cases": len(case_set.cases),
        "kept_local": kept_local,
        "decision_phrases": {
            "patterns": "Week 1 brief guard DECISION_RE and DECISION_PHRASE_RE",
            "exempt_coverage_names": list(EXEMPT_NAMES),
            "panel_own_texts": len(set(own_texts)),
            "fixed_strings": len(set(fixed_strings())),
            "seeded_claim_texts": len(set(reasons)),
            "hits": {**rendered["hits"], **fixed["hits"], **seeded["hits"]},
            "reviewed": {**rendered["reviewed"], **fixed["reviewed"], **seeded["reviewed"]},
        },
        "checklist": checklist,
        "checklist_passed": sum(item["passed"] for item in checklist),
        "demo": demo,
        "demo_passed": sum(item["passed"] for item in demo),
        "demo_claims": sorted({item["claim_number"] for item in demo if item["passed"]}),
        "citations_opened": {"unique_urls": len(opened), "open_ok": sum(opened.values())},
    }


CHECKLIST_KEYS = (
    "names_document",
    "citations_valid",
    "citations_open",
    "missing_after_check",
    "wording_and_server_labels",
    "no_decision_language",
)


def _checklist_row(case: dict, row: dict, panel, resolution: Resolved) -> dict:
    document = {p.passage_id: p for p in resolution.document.passages}
    verbatim = all(
        item.passage.passage_id in document
        and item.passage.source_text == document[item.passage.passage_id].source_text
        for item in panel.passages
    )
    labels_ok = all(
        item.amount_label in ("", DOCUMENT_LABEL, NOT_MIGRATED_LABEL)
        and (not item.label or any(form.match(item.label) for form in LABEL_FORMS))
        for item in panel.passages
    )
    own = [t for t in panel.own_text() if t not in REVIEWED_NOTICES]
    missing_ok = row.get("amount_missing_ok", True) if case.get("amount_case") else True
    return {
        "id": case["id"],
        "claim_number": case["claim_number"],
        "names_document": panel.doc_id == case["expected_doc_id"] and bool(panel.selection_reason),
        "citations_valid": row["citations_valid"] == row["citations_total"],
        "missing_after_check": missing_ok,
        "missing_statements": len(panel.missing),
        "wording_and_server_labels": verbatim and labels_ok,
        "no_decision_language": not any(decision_hits(t) for t in own),
        "_urls": row.get("citation_urls", []),
    }


def _demo_row(case: dict, row: dict) -> dict:
    required = [r["passage_id"] for r in case["required"]]
    shown = [pid for pid in required if pid in row.get("shown", [])]
    claim = case["claim_number"]
    citation = citation_path(claim, case["expected_doc_id"], shown[0]) if shown else ""
    return {
        "id": case["id"],
        "claim_number": claim,
        "required_shown": bool(shown),
        "all_required": bool(row.get("all_required")),
        "passage": shown[0] if shown else None,
        "citation": citation,
    }


# Main -----------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    del argv
    settings = Settings.from_env()
    journal_path = DEFAULT_OUT / "live-journal.jsonl"
    try:
        catalog = PolicyCatalog.load(settings.policy_documents_dir)
        journal = read_journal(journal_path)
        report = {
            "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git": git_state(),
            "contractor_baseline": contractor_baseline(),
            "payloads": payload_check(catalog, DEFAULT_OUT / "dry-run", journal),
            "question_latency": question_latency(journal),
            "panels": panel_checks(settings),
        }
    except (EvalError, OSError) as error:
        print(f"Report checks stopped: {error}", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = report["run_at"].replace(":", "").replace("-", "")
    path = OUT_DIR / f"report-checks-{stamp}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"Results: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
