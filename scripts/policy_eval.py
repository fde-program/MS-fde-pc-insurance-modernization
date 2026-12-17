"""T4 offline evaluation of policy-wording retrieval, and T2 AC9 tuning.

    uv run python -m scripts.policy_eval              # tuning subset: grid and selection
    uv run python -m scripts.policy_eval --grid       # print the threshold grid only
    uv run python -m scripts.policy_eval --held-out   # frozen configuration only

Method: docs/week-02/evaluation.md, section 1. Offline only: the vector cache is
opened read-only and no embedder exists, so nothing can be sent out. Tuning drops the
held-out cases right after reading the file. The held-out run checks the frozen
configuration, the case-file hash and the pipeline commit before it reads them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from app.config import Settings
from app.modernization.embeddings import PRIVACY_BLOCKED
from app.modernization.policy_documents import (
    Ambiguous,
    NoDocument,
    PolicyCatalog,
    PolicyDocument,
    Resolution,
    Resolved,
)
from app.modernization.policy_privacy import PrivacyBoundary, default_boundary
from app.modernization.policy_results import DOCUMENT_LABEL, NOT_MIGRATED_LABEL, build_panel
from app.modernization.policy_retrieval import (
    CACHE_KEY,
    CONFIG_PATH,
    PolicySearcher,
    RetrievalConfig,
)
from app.modernization.vector_cache import VectorCache, text_hash
from app.seed import seed_database

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CASES_PATH = PROJECT_ROOT / "training" / "evaluation" / "policy_cases.json"
AMOUNT_TRUTH_PATH = PROJECT_ROOT / "training" / "evaluation" / "policy_amount_truth.json"
# Written after the freeze, from the documents only (section 1.9); not a pipeline file.
HELD_OUT_TRUTH_PATH = PROJECT_ROOT / "training" / "evaluation" / "policy_amount_truth_held_out.json"
OUT_DIR = PROJECT_ROOT / ".local" / "policy-eval"
# Everything a measured figure depends on, the policy corpus included; the held-out run
# refuses changes here (the frozen configuration and the held-out truth excepted).
PIPELINE_PATHS = ("app", "scripts", "training/evaluation", "fixtures/policy_documents")

KS = (3, 5)
RRF_K = 60
QUANTILES = (0.10, 0.25, 0.50, 0.75, 0.90)
GRID_TOP_N = 5
BM25_MINIMAL = 0.0
DENSE_MINIMAL = -1.0
METHODS = ("hybrid", "bm25", "dense")
CITATION_ACTOR = "eli.brooks"  # an adjuster; every role has view_claim

EXIT_NO_GO = 3

# The two amount labels the spec allows (section 3.5); the truth names which one applies.
AMOUNT_LABELS = {"document": DOCUMENT_LABEL, "not_migrated": NOT_MIGRATED_LABEL}
_FIGURE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\b\d+(?:\.\d+)?\s?%")
_MISSING_RE = re.compile(r"^The (?P<amount>.+) is not stated in policy document (?P<doc>\S+)$")


class EvalError(RuntimeError):
    """The evaluation cannot run as defined; nothing is measured."""


Pair = tuple[str, str]


# Cases ------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseSet:
    cases: tuple[dict, ...]
    split: str
    set_version: str
    sha256: str


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_cases(path: Path = CASES_PATH, split: str = "tuning") -> CaseSet:
    """Read the case file (never written) and keep one split only."""
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8"))
    kept = tuple(case for case in data["cases"] if case["split"] == split)
    if not kept:
        raise EvalError(f"no {split} cases in {path.name}")
    return CaseSet(kept, split, str(data["set_version"]), hashlib.sha256(raw).hexdigest())


def load_amount_truth(path: Path = AMOUNT_TRUTH_PATH) -> dict[str, dict]:
    """Hand-written amount ground truth, independent of the T3 amount check."""
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def corpus_sha256(folder: Path) -> str:
    """One hash over every policy document: relative path and bytes, in sorted order."""
    digest = hashlib.sha256()
    files = sorted(p for p in folder.rglob("*.md") if p.is_file())
    if not files:
        raise EvalError(f"no policy documents in {folder}")
    for path in files:
        digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def pairs(items: Iterable[dict]) -> set[Pair]:
    return {(item["doc_id"], item["passage_id"]) for item in items}


# Held-out guard ---------------------------------------------------------------


class GitProbe:
    """The git facts the held-out guard needs. Tests use a fake."""

    def _git(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    @property
    def _config(self) -> str:
        return CONFIG_PATH.relative_to(PROJECT_ROOT).as_posix()

    @property
    def _truth(self) -> str:
        return HELD_OUT_TRUTH_PATH.relative_to(PROJECT_ROOT).as_posix()

    def _commits(self, revisions: str, path: str) -> list[str]:
        return self._git("log", "--format=%H", revisions, "--", path).split()

    def pipeline_changes(self, commit: str) -> list[str]:
        """Pipeline files changed since ``commit``, committed or not.

        The frozen configuration and the held-out amount truth have their own checks.
        """
        found: set[str] = set()
        committed = self._git("diff", "--name-only", commit, "--", *PIPELINE_PATHS)
        local = self._git("status", "--porcelain", "--", *PIPELINE_PATHS)
        for name in [*committed.splitlines(), *(line[3:] for line in local.splitlines())]:
            if name.strip() and name.strip() not in {self._config, self._truth}:
                found.add(name.strip())
        return sorted(found)

    def config_commits_since(self, commit: str) -> int:
        return len(self._commits(f"{commit}..HEAD", self._config))

    def config_dirty(self) -> bool:
        return bool(self._git("status", "--porcelain", "--", self._config).strip())

    def truth_state(self, commit: str) -> str:
        """'after_freeze' when the held-out truth is committed, clean and first appears
        after the freeze commit; otherwise why not."""
        if self._git("status", "--porcelain", "--", self._truth).strip():
            return "uncommitted"
        freeze = self._commits(f"{commit}..HEAD", self._config)
        if not freeze:
            return "no_freeze"
        if self._commits(freeze[-1], self._truth):  # the freeze commit or earlier
            return "before_freeze"
        return "after_freeze" if self._commits(f"{freeze[-1]}..HEAD", self._truth) else "absent"


def require_held_out(
    cases_sha256: str,
    config_path: Path = CONFIG_PATH,
    git: GitProbe | None = None,
    *,
    corpus: str,
    need_truth: bool = True,
) -> tuple[RetrievalConfig, dict]:
    """Refuse a held-out run unless configuration, data and pipeline are frozen.

    - status frozen, for the current cache key, with the fixed RRF constant;
    - the case file and the policy corpus are byte-identical to the ones tuned on;
    - no pipeline file changed since the pipeline commit, committed or local;
    - the configuration was changed by exactly one commit since then (the freeze) and
      has no local edits, so it is the committed frozen version;
    - with ``need_truth``: the held-out amount truth was committed after the freeze
      and has no local edits (section 1.9).
    """
    git = git or GitProbe()
    config = RetrievalConfig.load(config_path)
    config.require_frozen()
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if config.rrf_k != RRF_K:
        raise EvalError(f"the frozen RRF constant is not {RRF_K}")
    for name in ("baseline_bm25_threshold", "baseline_dense_threshold", "keyword_bm25_threshold"):
        if not isinstance(raw.get(name), int | float):
            raise EvalError(f"the frozen configuration has no {name}")
    if raw.get("cases_sha256") != cases_sha256:
        raise EvalError("the case file differs from the one the configuration was frozen with")
    if raw.get("corpus_sha256") != corpus:
        raise EvalError("the policy corpus differs from the one the configuration was frozen with")
    commit = raw.get("pipeline_commit")
    if not commit:
        raise EvalError("the frozen configuration names no pipeline commit")
    changed = git.pipeline_changes(commit)
    if changed:
        raise EvalError(f"pipeline files changed since the frozen commit: {changed}")
    if git.config_dirty():
        raise EvalError("the configuration file has uncommitted changes")
    if git.config_commits_since(commit) != 1:
        raise EvalError("the configuration must be changed by exactly one freeze commit")
    if need_truth:
        state = git.truth_state(commit)
        if state != "after_freeze":
            raise EvalError(f"the held-out amount truth is not ready ({state})")
    return config, raw


# Context and preflight --------------------------------------------------------


def seeded_snapshots() -> dict[str, dict]:
    """Each seeded claim's frozen coverage snapshot, as the app stores it."""
    # Windows may still hold the seeded file briefly; a leftover temp file is harmless.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "eval.db"
        seed_database(path)
        connection = sqlite3.connect(path)
        try:
            rows = connection.execute(
                "SELECT claim_number, coverage_snapshot_json FROM claims"
            ).fetchall()
        finally:
            connection.close()
    return {claim: json.loads(snapshot) for claim, snapshot in rows}


@dataclass
class Context:
    catalog: PolicyCatalog
    boundary: PrivacyBoundary
    searcher: PolicySearcher
    snapshots: dict[str, dict] = field(default_factory=dict)
    documents_dir: Path | None = None
    amount_truth: dict[str, dict] = field(default_factory=dict)
    _lines: dict[str, list[str]] = field(default_factory=dict)
    # The production degradation path: hybrid search with no passage vectors, so it
    # falls back to keywords exactly as the panel does when embeddings are unavailable.
    fallback_searcher: PolicySearcher | None = None

    def resolve(self, case: dict) -> Resolution:
        return self.catalog.resolve(case["policy_number"], date.fromisoformat(case["date_of_loss"]))

    def passages(self, resolution: Resolved):
        return tuple(p for p in resolution.document.passages if not self.boundary.identity_row(p))

    def source_lines(self, document: PolicyDocument) -> list[str]:
        """The raw document file, for checking amounts against the source."""
        if document.doc_id not in self._lines:
            assert self.documents_dir is not None
            found = sorted(self.documents_dir.rglob(document.source_name))
            if len(found) != 1:
                raise EvalError(f"source file for {document.doc_id} not found exactly once")
            self._lines[document.doc_id] = found[0].read_text(encoding="utf-8").splitlines()
        return self._lines[document.doc_id]


def open_cache(path: Path) -> VectorCache:
    cache = VectorCache.open_read_only(path, CACHE_KEY)  # a key mismatch raises
    if cache is None:
        raise EvalError(f"no vector cache at {path}")
    return cache


def build_context(settings: Settings, cache: VectorCache) -> Context:
    catalog = PolicyCatalog.load(settings.policy_documents_dir)
    boundary = default_boundary(catalog)  # the ingestion boundary, so hashes match
    config = RetrievalConfig(status="draft", k=KS[0], bm25_threshold=0.0, dense_threshold=0.0)
    searcher = PolicySearcher(boundary, config, cache=cache, embedder=None)
    return Context(
        catalog,
        boundary,
        searcher,
        seeded_snapshots(),
        settings.policy_documents_dir,
        load_amount_truth(),
        fallback_searcher=PolicySearcher(boundary, config, cache=None, embedder=None),
    )


def resolver_state(resolution: Resolution) -> tuple[str, str | None]:
    if isinstance(resolution, Resolved):
        return "resolved", resolution.document.doc_id
    if isinstance(resolution, NoDocument):
        return "no_document", None
    if isinstance(resolution, Ambiguous):
        return "ambiguous", None
    raise EvalError(f"unknown resolution {type(resolution).__name__}")


def preflight(ctx: Context, cases: Iterable[dict]) -> dict[str, str]:
    """Stop on a wrong resolver outcome or a missing vector.

    Returns the questions the privacy boundary keeps local (expected, not failures).
    """
    cache = ctx.searcher.cache
    assert cache is not None
    kept_local: dict[str, str] = {}
    problems: list[str] = []
    for case in cases:
        resolution = ctx.resolve(case)
        state = resolver_state(resolution)
        if state != (case["expected_resolver_state"], case["expected_doc_id"]):
            problems.append(f"{case['id']}: resolver gave {state[0]} {state[1] or ''}".strip())
            continue
        if not isinstance(resolution, Resolved):
            continue
        hashes = set()
        for passage in ctx.passages(resolution):
            outbound = ctx.boundary.passage_input(passage)
            if outbound.text is not None:
                hashes.add(text_hash(outbound.text))
        missing = len(hashes - set(cache.get_many(hashes)))
        if missing:
            doc_id = resolution.document.doc_id
            problems.append(f"{case['id']}: {missing} passage vectors missing for {doc_id}")
        outbound = ctx.boundary.question_input(case["question"])
        if outbound.text is None:
            kept_local[case["id"]] = outbound.reason or PRIVACY_BLOCKED
        elif cache.get(text_hash(outbound.text)) is None:
            problems.append(f"{case['id']}: question vector missing")
    if problems:
        raise EvalError("evaluation preflight failed: " + "; ".join(problems))
    return kept_local


def check_fallback(case_id: str, method: str, reason: str, kept_local: dict[str, str]) -> None:
    """Dense and hybrid may lose the query vector only for a question kept local."""
    if method != "bm25" and reason:
        if not (case_id in kept_local and reason == PRIVACY_BLOCKED):
            raise EvalError(f"{case_id}: unexpected fallback {reason}")


# Grid -------------------------------------------------------------------------


def quantile_values(scores: list[float], digits: int, minimal: float) -> tuple[float, ...]:
    if not scores:
        raise EvalError("no scores to build the threshold grid from")
    ordered = sorted(scores)
    values = {round(ordered[round(q * (len(ordered) - 1))], digits) for q in QUANTILES}
    return tuple(sorted({minimal, *values}))


def threshold_grid(
    ctx: Context, cases: Iterable[dict], kept_local: dict[str, str]
) -> dict[str, tuple[float, ...]]:
    """Section 1.6: top-5 raw scores per resolved tuning question; labels unused."""
    bm25: list[float] = []
    dense: list[float] = []
    for case in cases:
        resolution = ctx.resolve(case)
        if not isinstance(resolution, Resolved):
            continue
        for method, pool in (("bm25", bm25), ("dense", dense)):
            result = ctx.searcher.search(resolution, case["question"], method=method, log=False)
            check_fallback(case["id"], method, result.fallback_reason, kept_local)
            if method == "bm25":
                raw = [s.bm25 for s in result.ranking if s.bm25 > 0]
            else:
                raw = [s.dense for s in result.ranking if s.dense is not None]
            pool.extend(sorted(raw, reverse=True)[:GRID_TOP_N])
    return {
        "bm25": quantile_values(bm25, 1, BM25_MINIMAL),
        "dense": quantile_values(dense, 2, DENSE_MINIMAL),
    }


# One case ---------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    method: str
    k: int
    bm25_threshold: float | None
    dense_threshold: float | None
    keyword_threshold: float | None = None  # keyword-only fallback; None = bm25_threshold

    def label(self) -> str:
        tb = "-" if self.bm25_threshold is None else f"{self.bm25_threshold:g}"
        td = "-" if self.dense_threshold is None else f"{self.dense_threshold:g}"
        kw = "" if self.keyword_threshold is None else f" keyword>={self.keyword_threshold:g}"
        return f"{self.method} K={self.k} bm25>={tb} dense>={td}{kw}"


def _search_config(config: Config) -> RetrievalConfig:
    # A standalone method ignores the other threshold; an unreachable value makes it so.
    tb = 1e9 if config.bm25_threshold is None else config.bm25_threshold
    td = 2.0 if config.dense_threshold is None else config.dense_threshold
    return RetrievalConfig(
        "draft", config.k, tb, td, rrf_k=RRF_K, keyword_bm25_threshold=config.keyword_threshold
    )


def citation_path(claim: str, doc_id: str, passage_id: str) -> str:
    return f"/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}"


def figures(text: str) -> list[str]:
    return [re.sub(r"\s", "", f) for f in _FIGURE_RE.findall(text)]


def amount_checks(ctx: Context, case: dict, doc: PolicyDocument, panel, claim: str) -> dict:
    """Type-aware amount result against the hand-written truth; each part separately."""
    truth = ctx.amount_truth.get(case["id"])
    if truth is None:  # never a silent exclusion: the run stops
        raise EvalError(f"{case['id']}: amount case without amount truth")
    if truth["doc_id"] != doc.doc_id:
        raise EvalError(f"{case['id']}: amount truth names another document")
    items = {item.passage.passage_id: item for item in panel.passages}
    lines = ctx.source_lines(doc)
    expected = list(truth["found"])
    present = [pid for pid in expected if pid in items]
    values_ok = labels_ok = True
    citations_ok: bool | None = True if claim else None  # no claim page, no link (N/A)
    for pid in present:
        item = items[pid]
        source = "\n".join(lines[item.passage.line_start - 1 : item.passage.line_end])
        shown = figures(item.passage.source_text)
        values_ok &= bool(shown) and shown == figures(source)
        labels_ok &= item.amount_label == AMOUNT_LABELS[truth["labels"][pid]]
        if claim:
            citations_ok &= item.citation.split("#", 1)[0] == citation_path(claim, doc.doc_id, pid)
    stated: list[str] = []
    missing_doc_ok = True
    for missing in panel.missing:
        match = _MISSING_RE.match(missing.statement)
        if match is None:
            raise EvalError(f"{case['id']}: unrecognised missing statement")
        stated.append(match.group("amount"))
        missing_doc_ok &= match.group("doc") == doc.doc_id
    false_missing = sorted(set(stated) - set(truth["missing"]))
    absent_missing = sorted(set(truth["missing"]) - set(stated))
    result = {
        "amount_evaluated": True,
        "amount_present": len(present) == len(expected),
        "amount_values": values_ok,
        "amount_labels": labels_ok,
        "amount_citations": citations_ok,
        "amount_missing_ok": not false_missing and not absent_missing and missing_doc_ok,
        "amount_false_missing": false_missing,
        "amount_absent_missing": absent_missing,
    }
    result["amount_ok"] = all(
        result[k] is not False
        for k in (
            "amount_present",
            "amount_values",
            "amount_labels",
            "amount_citations",
            "amount_missing_ok",
        )
    )
    return result


def evaluate_case(
    ctx: Context,
    case: dict,
    config: Config,
    kept_local: dict[str, str],
    *,
    fallback: bool = False,
) -> dict:
    resolution = ctx.resolve(case)
    state = resolver_state(resolution)
    row: dict = {
        "id": case["id"],
        "category": case["category"],
        "group": case["group"],
        "vocabulary_gap": bool(case.get("vocabulary_gap")),
        "resolver_ok": state == (case["expected_resolver_state"], case["expected_doc_id"]),
    }
    if not isinstance(resolution, Resolved):
        row["resolved"] = False
        return row
    searcher = ctx.fallback_searcher if fallback else ctx.searcher
    assert searcher is not None
    searcher.config = _search_config(config)
    result = searcher.search(resolution, case["question"], method=config.method, log=False)
    if fallback:
        if not result.keyword_only:
            raise EvalError(f"{case['id']}: the fallback run did not degrade to keywords")
    else:
        check_fallback(case["id"], config.method, result.fallback_reason, kept_local)
    claim = case.get("claim_number") or ""
    panel, _ = build_panel(
        claim_number=claim,
        resolution=resolution,
        snapshot=ctx.snapshots.get(claim, {}),
        question=case["question"],
        result=result,
        boundary=ctx.boundary,
    )
    doc = resolution.document
    ranked = [(s.passage.doc_id, s.passage.passage_id) for s in result.passages]
    shown = [(p.passage.doc_id, p.passage.passage_id) for p in panel.passages]
    required, forbidden = pairs(case["required"]), pairs(case["must_not_return"])
    critical = pairs(r for r in case["required"] if r.get("critical"))
    answerable = bool(case["answerable"])

    def wrong(items: list[Pair]) -> tuple[int, int]:
        other_policy = other_version = 0
        for doc_id, _ in items:
            if doc_id == case["expected_doc_id"]:
                continue
            owner = ctx.catalog.documents.get(doc_id)
            if owner is not None and owner.policy_number == case["policy_number"]:
                other_version += 1
            else:
                other_policy += 1
        return other_policy, other_version

    row.update(
        resolved=True,
        answerable=answerable,
        kept_local=case["id"] in kept_local,
        keyword_only=result.keyword_only,
        ranked=[pid for _, pid in ranked],
        shown=[pid for _, pid in shown],
        forbidden_ranked=bool(forbidden & set(ranked)),
        forbidden_panel=bool(forbidden & set(shown)),
        cross_ranked=wrong(ranked)[0],
        version_ranked=wrong(ranked)[1],
        cross_panel=wrong(shown)[0],
        version_panel=wrong(shown)[1],
        panel_results=panel.state == "results",
        ranked_results=bool(ranked),
        passages_shown=len(shown),
        chars_shown=sum(len(p.passage.source_text) for p in panel.passages),
        elapsed_ms=result.elapsed_ms,
    )
    if answerable:
        found = required & set(ranked)
        row.update(
            hit=int(bool(found)),
            recall=len(found) / len(required) if required else 0.0,
            precision=len(found) / len(ranked) if ranked else 0.0,
            empty=not ranked,
            fqs_retrieval=bool(found),
            fqs_panel=bool(required & set(shown)),
            all_required=required <= set(shown),
            critical_missed=sorted(pid for _, pid in critical - set(shown)),
            required_missed_ranked=sorted(pid for _, pid in required - set(ranked)),
        )
    # Spec criterion 5: every shown passage stating an amount carries an allowed label.
    row["unlabelled_amounts"] = sorted(
        p.passage.passage_id
        for p in panel.passages
        if figures(p.passage.source_text) and p.amount_label not in AMOUNT_LABELS.values()
    )
    if case.get("amount_case"):
        row.update(amount_checks(ctx, case, doc, panel, claim))
    if claim:  # every case with a claim page, whatever its group (T4 AC6, criterion 3)
        ids = {p.passage_id for p in doc.passages}
        links = [(p.citation, p.passage.passage_id) for p in panel.passages]
        links += [  # "Declarations checked" next to a missing-amount statement
            (m.checked_url, m.checked_url.split("#", 1)[0].rsplit("/", 1)[-1])
            for m in panel.missing
            if m.checked_url
        ]
        urls = [url.split("#", 1)[0] for url, _ in links]
        valid = [
            url == citation_path(claim, doc.doc_id, pid) and pid in ids
            for url, (_, pid) in zip(urls, links, strict=True)
        ]
        row.update(
            citation_urls=urls,
            citations_total=len(valid),
            citations_valid=sum(valid),
            citations_checked_links=sum(1 for m in panel.missing if m.checked_url),
        )
    return row


# Functional citation check ----------------------------------------------------


def verify_citations(urls: Iterable[str], settings: Settings) -> dict[str, bool]:
    """Open each citation in the app as an adjuster: 200 and the cited passage marked.

    A separate evidence level from the URL shape check. Uses a temporary seeded
    database; no vector cache is needed to render the document view.
    """
    from fastapi.testclient import TestClient

    from app.main import create_app

    results: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        app_settings = Settings(
            database_path=Path(folder) / "citations.db",
            session_secret="evaluation-only-secret",  # noqa: S106
            environment_name="evaluation",
            seed_on_start=True,
            policy_documents_dir=settings.policy_documents_dir,
            policy_vector_cache_path=Path(folder) / "no-cache.sqlite3",
        )
        seed_database(app_settings.database_path)
        with TestClient(create_app(app_settings)) as client:
            client.post("/session", data={"actor_id": CITATION_ACTOR}, follow_redirects=False)
            for url in sorted(set(urls)):
                passage_id = url.rsplit("/", 1)[-1]
                response = client.get(url, follow_redirects=False)
                marker = f'id="p-{passage_id}" class="policy-passage policy-passage--target"'
                results[url] = response.status_code == 200 and marker in response.text
    return results


# Aggregation and selection ----------------------------------------------------


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate(rows: list[dict]) -> dict:
    resolved = [r for r in rows if r["resolved"]]
    answerable = [r for r in resolved if r["answerable"]]
    unanswerable = [r for r in resolved if not r["answerable"]]
    vocab = [r for r in answerable if r["vocabulary_gap"]]
    false_results = sum(r["panel_results"] for r in unanswerable)
    wrong_refusals = sum(not r["panel_results"] for r in answerable)
    amount = [r for r in resolved if r.get("amount_evaluated")]
    amount_parts = ("present", "values", "labels", "missing_ok")
    amount_cited = [r for r in amount if r["amount_citations"] is not None]
    cites = [r for r in resolved if "citations_total" in r]
    acceptance = (len(answerable) - wrong_refusals) / len(answerable) if answerable else None
    rejection = (len(unanswerable) - false_results) / len(unanswerable) if unanswerable else None
    return {
        "cases": len(rows),
        "resolved": len(resolved),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "resolver_ok": sum(r["resolver_ok"] for r in rows),
        "forbidden_ranked": sum(r["forbidden_ranked"] for r in resolved),
        "forbidden_panel": sum(r["forbidden_panel"] for r in resolved),
        "cross_policy_ranked": sum(r["cross_ranked"] for r in resolved),
        "cross_policy_panel": sum(r["cross_panel"] for r in resolved),
        "wrong_version_ranked": sum(r["version_ranked"] for r in resolved),
        "wrong_version_panel": sum(r["version_panel"] for r in resolved),
        "critical_missed": sum(len(r["critical_missed"]) for r in answerable),
        "false_results": false_results,
        "false_results_ranked": sum(r["ranked_results"] for r in unanswerable),
        "correct_rejections": len(unanswerable) - false_results,
        "wrong_refusals": wrong_refusals,
        "no_match_accuracy": (
            (len(resolved) - false_results - wrong_refusals) / len(resolved) if resolved else None
        ),
        # Both classes on their own: the overall figure hides a 0% rejection rate (F3).
        "answerable_acceptance": acceptance,
        "correct_rejection_rate": rejection,
        "balanced_accuracy": (
            None if acceptance is None or rejection is None else (acceptance + rejection) / 2
        ),
        "false_result_cases": [r["id"] for r in unanswerable if r["panel_results"]],
        "wrong_refusal_cases": [r["id"] for r in answerable if not r["panel_results"]],
        "critical_missed_cases": {
            r["id"]: r["critical_missed"] for r in answerable if r["critical_missed"]
        },
        "hit": _mean([r["hit"] for r in answerable]),
        "recall": _mean([r["recall"] for r in answerable]),
        "precision": _mean([r["precision"] for r in answerable]),
        "empty_answerable": sum(r["empty"] for r in answerable),
        "all_required": sum(r["all_required"] for r in answerable),
        "fqs_retrieval": sum(r["fqs_retrieval"] for r in answerable),
        "fqs_panel": sum(r["fqs_panel"] for r in answerable),
        "vocab_cases": len(vocab),
        "vocab_fqs_retrieval": sum(r["fqs_retrieval"] for r in vocab),
        "vocab_fqs_panel": sum(r["fqs_panel"] for r in vocab),
        "mean_passages": _mean([r["passages_shown"] for r in resolved]),
        "mean_chars": _mean([r["chars_shown"] for r in resolved]),
        "amount_cases": len(amount),
        "amount_ok": sum(r["amount_ok"] for r in amount),
        **{f"amount_{p}": sum(r[f"amount_{p}"] for r in amount) for p in amount_parts},
        "amount_citations": f"{sum(r['amount_citations'] for r in amount_cited)}"
        f"/{len(amount_cited)}",
        "amount_failed_cases": [r["id"] for r in amount if not r["amount_ok"]],
        "unlabelled_amounts": sum(len(r["unlabelled_amounts"]) for r in resolved),
        "citation_cases": len(cites),
        "citations_total": sum(r["citations_total"] for r in cites),
        "citations_valid": sum(r["citations_valid"] for r in cites),
        "citations_checked_links": sum(r["citations_checked_links"] for r in cites),
        "citation_cases_empty": sum(r["citations_total"] == 0 for r in cites),
        "mean_ms": _mean([r["elapsed_ms"] for r in resolved]),
        "max_ms": max((r["elapsed_ms"] for r in resolved), default=None),
    }


def by_category(rows: list[dict]) -> dict[str, dict]:
    return {
        category: aggregate([r for r in rows if r["category"] == category])
        for category in sorted({r["category"] for r in rows})
    }


def hard_constraints_met(summary: dict) -> bool:
    return (
        summary["resolver_ok"] == summary["cases"]
        and summary["cross_policy_ranked"] == 0
        and summary["cross_policy_panel"] == 0
        and summary["wrong_version_ranked"] == 0
        and summary["wrong_version_panel"] == 0
        and summary["forbidden_ranked"] == 0
        and summary["forbidden_panel"] == 0
    )


def _keep_best(items: list, key: Callable, *, highest: bool) -> list:
    best = (max if highest else min)(key(i) for i in items)
    return [i for i in items if key(i) == best]


def select(results: list[tuple[Config, dict]], answerable: int) -> tuple[Config, dict] | None:
    """Section 1.5, step by step. None means NO-GO: nothing meets the hard constraints."""
    items = [item for item in results if hard_constraints_met(item[1])]
    if not items:
        return None
    items = _keep_best(items, lambda i: i[1]["critical_missed"], highest=False)
    items = _keep_best(items, lambda i: i[1]["no_match_accuracy"], highest=True)
    items = _keep_best(items, lambda i: i[1]["false_results"], highest=False)
    band = max(i[1]["recall"] for i in items) - 1 / answerable
    items = [i for i in items if i[1]["recall"] >= band - 1e-9]
    items = _keep_best(items, lambda i: i[1]["precision"], highest=True)
    items = _keep_best(items, lambda i: i[1]["mean_chars"], highest=False)
    items = _keep_best(items, lambda i: i[1]["mean_passages"], highest=False)
    items = _keep_best(items, lambda i: i[0].k, highest=False)
    items = _keep_best(items, lambda i: i[0].bm25_threshold or 0.0, highest=True)
    items = _keep_best(items, lambda i: i[0].dense_threshold or 0.0, highest=True)
    return items[0]


# Runs -------------------------------------------------------------------------


def configs_for(method: str, grid: dict, ks: Iterable[int] = KS) -> list[Config]:
    bm = grid["bm25"] if method != "dense" else (None,)
    de = grid["dense"] if method != "bm25" else (None,)
    return [Config(method, k, tb, td) for k in ks for tb in bm for td in de]


def run_config(
    ctx: Context,
    cases: tuple[dict, ...],
    config: Config,
    kept_local: dict[str, str],
    *,
    fallback: bool = False,
) -> list[dict]:
    return [evaluate_case(ctx, case, config, kept_local, fallback=fallback) for case in cases]


def _detail(config: Config, rows: list[dict]) -> dict:
    return {
        "config": config.label(),
        "summary": aggregate(rows),
        "by_category": by_category(rows),
        "rows": rows,
    }


def _meta(case_set: CaseSet, ctx: Context) -> dict:
    assert ctx.documents_dir is not None
    return {
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git": git_state(),
        "cache_key": CACHE_KEY.as_dict(),
        "rrf_k": RRF_K,
        "cases": {
            "split": case_set.split,
            "set_version": case_set.set_version,
            "sha256": case_set.sha256,
            "count": len(case_set.cases),
        },
        "amount_truth_sha256": file_sha256(AMOUNT_TRUTH_PATH),
        "corpus_sha256": corpus_sha256(ctx.documents_dir),
    }


def _citations_checked(detail: dict, settings: Settings | None) -> None:
    """Add the functional citation result for one configuration (separate evidence)."""
    urls = [u for row in detail["rows"] for u in row.get("citation_urls", [])]
    if settings is None or not urls:
        detail["citations_opened"] = None
        return
    opened = verify_citations(urls, settings)
    detail["citations_opened"] = {
        "links_shown": len(urls),
        "unique_urls": len(opened),
        "open_ok": sum(opened.values()),
        "failed": sorted(u for u, ok in opened.items() if not ok),
    }


def tune(ctx: Context, case_set: CaseSet, settings: Settings | None = None) -> dict:
    if case_set.split != "tuning":
        raise EvalError("tuning runs on the tuning subset only")
    cases = case_set.cases
    kept_local = preflight(ctx, cases)
    grid = threshold_grid(ctx, cases, kept_local)
    answerable = sum(
        1 for c in cases if c["answerable"] and c["expected_resolver_state"] == "resolved"
    )
    runs = {
        m: [(c, run_config(ctx, cases, c, kept_local)) for c in configs_for(m, grid)]
        for m in METHODS
    }
    summaries = {m: [(c, aggregate(rows)) for c, rows in runs[m]] for m in METHODS}
    rows_of = {(m, c): rows for m in METHODS for c, rows in runs[m]}

    def pick(method: str, k: int | None = None):
        pool = [(c, a) for c, a in summaries[method] if k is None or c.k == k]
        return select(pool, answerable)

    hybrid = pick("hybrid")
    per_k = {m: {k: pick(m, k) for k in KS} for m in METHODS}
    selected: dict[str, dict | None] = {"hybrid": None, "bm25": None, "dense": None}
    extra = {}
    if hybrid is not None:
        h = hybrid[0]
        selected["hybrid"] = _detail(h, rows_of[("hybrid", h)])
        _citations_checked(selected["hybrid"], settings)
        for m in ("bm25", "dense"):
            chosen = per_k[m][h.k]
            selected[m] = None if chosen is None else _detail(chosen[0], rows_of[(m, chosen[0])])
        other_k = KS[1] if h.k == KS[0] else KS[0]
        other = Config("hybrid", other_k, h.bm25_threshold, h.dense_threshold)
        extra["hybrid_other_k_same_thresholds"] = _detail(
            other, run_config(ctx, cases, other, kept_local)
        )
        # Production degradation path (M2): hybrid with no vectors, keyword-only at the
        # standalone BM25 threshold tuned above; and at the hybrid BM25 threshold, which
        # is what keyword-only mode used before, for comparison.
        standalone = per_k["bm25"][h.k]
        if standalone is not None:
            fallbacks = {
                "keyword_fallback": standalone[0].bm25_threshold,
                "keyword_fallback_at_hybrid_threshold": h.bm25_threshold,
            }
            for name, keyword in fallbacks.items():
                config = Config("hybrid", h.k, h.bm25_threshold, h.dense_threshold, keyword)
                rows = run_config(ctx, cases, config, kept_local, fallback=True)
                extra[name] = _detail(config, rows)
    found = hybrid is not None
    return {
        **(meta := _meta(case_set, ctx)),
        "cases": {**meta["cases"], "answerable": answerable},
        "kept_local": kept_local,
        "grid": grid,
        "configs_evaluated": {m: len(runs[m]) for m in METHODS},
        "tuning_config_found": found,
        "release_status": "not evaluated: needs the frozen configuration and the held-out run",
        "selected": selected,
        "per_k": {
            m: {
                str(k): None if s is None else {"config": s[0].label(), "summary": s[1]}
                for k, s in per_k[m].items()
            }
            for m in METHODS
        },
        "extra": extra,
        "all": {m: [{"config": c.label(), "summary": a} for c, a in summaries[m]] for m in METHODS},
    }


def held_out(
    ctx: Context, case_set: CaseSet, config: RetrievalConfig, raw: dict, settings: Settings
) -> dict:
    """One run at the frozen values only. Never tunes; criterion 10 from the panel FQS."""
    if case_set.split != "held_out":
        raise EvalError("the held-out run needs the held-out subset")
    cases = case_set.cases
    kept_local = preflight(ctx, cases)
    configs = {
        "hybrid": Config("hybrid", config.k, config.bm25_threshold, config.dense_threshold),
        "bm25": Config("bm25", config.k, float(raw["baseline_bm25_threshold"]), None),
        "dense": Config("dense", config.k, None, float(raw["baseline_dense_threshold"])),
    }
    details = {n: _detail(c, run_config(ctx, cases, c, kept_local)) for n, c in configs.items()}
    fallback = Config(
        "hybrid",
        config.k,
        config.bm25_threshold,
        config.dense_threshold,
        config.keyword_threshold,
    )
    details["keyword_fallback"] = _detail(
        fallback, run_config(ctx, cases, fallback, kept_local, fallback=True)
    )
    _citations_checked(details["hybrid"], settings)
    hybrid_rows = {r["id"]: r for r in details["hybrid"]["rows"]}
    bm25_rows = {r["id"]: r for r in details["bm25"]["rows"]}
    vocab = [r for r in hybrid_rows.values() if r.get("answerable") and r["vocabulary_gap"]]
    hybrid_wins = sum(r["fqs_panel"] for r in vocab)
    bm25_wins = sum(bm25_rows[r["id"]]["fqs_panel"] for r in vocab)
    criterion_10 = {
        "cases": [r["id"] for r in vocab],
        "hybrid_panel_fqs": hybrid_wins,
        "bm25_panel_fqs": bm25_wins,
        "hybrid_retrieval_fqs": sum(r["fqs_retrieval"] for r in vocab),
        "bm25_retrieval_fqs": sum(bm25_rows[r["id"]]["fqs_retrieval"] for r in vocab),
        "regressions": [
            r["id"] for r in vocab if bm25_rows[r["id"]]["fqs_panel"] and not r["fqs_panel"]
        ],
        "misses": [r["id"] for r in vocab if not r["fqs_panel"]],
        "status": "pass" if vocab and hybrid_wins - bm25_wins >= 1 else "fail",
    }
    return {
        **_meta(case_set, ctx),
        "held_out_amount_truth_sha256": file_sha256(HELD_OUT_TRUTH_PATH),
        "frozen": {k: raw.get(k) for k in sorted(raw) if k != "rationale"},
        "kept_local": kept_local,
        "results": details,
        "criterion_10": criterion_10,
    }


def amount_truth_template(case_set: CaseSet) -> dict:
    """The held-out amount cases to label from the documents (section 1.9).

    Case ids, amount categories and expected documents only: no question text and no
    search result, so the truth is written from the source documents alone.
    """
    return {
        "schema_version": "1.0",
        "fictional": True,
        "note": "Fill from the policy documents only; see docs/week-02/evaluation.md 1.9.",
        "cases": {
            case["id"]: {
                "amount_case": case["amount_case"],
                "doc_id": case["expected_doc_id"],
                "found": [],
                "missing": [],
                "labels": {},
            }
            for case in case_set.cases
            if case.get("amount_case")
        },
    }


def git_state() -> dict:
    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()

    return {"head": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


def _write(report: dict, prefix: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = report["run_at"].replace(":", "").replace("-", "")
    path = OUT_DIR / f"{prefix}-{stamp}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--grid", action="store_true", help="print the threshold grid only")
    mode.add_argument("--held-out", action="store_true", help="run the frozen configuration")
    mode.add_argument(
        "--amount-truth-template",
        action="store_true",
        help="after the freeze: list the held-out amount cases that need truth (section 1.9)",
    )
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    try:
        if args.amount_truth_template:
            # Labels only, no search: the truth must not depend on any result.
            corpus = corpus_sha256(settings.policy_documents_dir)
            require_held_out(file_sha256(CASES_PATH), corpus=corpus, need_truth=False)
            template = amount_truth_template(load_cases(CASES_PATH, "held_out"))
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            path = OUT_DIR / "held-out-amount-truth-template.json"
            path.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")
            print(f"{len(template['cases'])} held-out amount cases need truth: {path}")
            return 0
        if args.held_out:
            # The guard runs on the file hashes before any held-out case is read.
            corpus = corpus_sha256(settings.policy_documents_dir)
            config, raw = require_held_out(file_sha256(CASES_PATH), corpus=corpus)
            case_set = load_cases(CASES_PATH, "held_out")
            ctx = build_context(settings, open_cache(settings.policy_vector_cache_path))
            ctx.amount_truth = load_amount_truth(HELD_OUT_TRUTH_PATH)
            report = held_out(ctx, case_set, config, raw, settings)
            print(f"Criterion 10: {report['criterion_10']['status']}")
            print(f"Results: {_write(report, 'held-out')}")
            return 0
        case_set = load_cases(CASES_PATH, "tuning")
        ctx = build_context(settings, open_cache(settings.policy_vector_cache_path))
        if args.grid:
            kept_local = preflight(ctx, case_set.cases)
            print(json.dumps(threshold_grid(ctx, case_set.cases, kept_local)))
            return 0
        report = tune(ctx, case_set, settings)
    except EvalError as error:
        print(f"Evaluation stopped: {error}", file=sys.stderr)
        return 2
    path = _write(report, "tuning")
    found = report["tuning_config_found"]
    print(f"Tuning configuration found: {found}. Release: {report['release_status']}")
    print(f"Results: {path}")
    return 0 if found else EXIT_NO_GO


if __name__ == "__main__":
    raise SystemExit(main())
