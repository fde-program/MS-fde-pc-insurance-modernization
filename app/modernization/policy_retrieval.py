"""Hybrid retrieval and answerability over one resolved policy document (T2 AC8-AC10).

- Only a Resolved document is searched (``passages_for``); "no document" and
  "ambiguous" end before any ranking or external call.
- BM25 (non-negative IDF) over every passage's retrieval_text, locally.
- Dense: dot product of normalised Titan V2 vectors, for passages whose sanitized
  embedding input is in the cache. Local-only passages rank by BM25 alone.
- Reciprocal rank fusion orders the passages; the relevance threshold uses the raw
  BM25 score and the dense similarity, never the RRF score.
- At most K passing passages are shown, never padded. Linked passages are then added
  with server labels, independently of K.
- No model writes text. The question is never logged.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from app.modernization.contracts import Embedder
from app.modernization.embeddings import (
    DIMENSIONS,
    EMBEDDING_INPUT_VERSION,
    NORMALIZE,
    PRIVACY_BLOCKED,
    TITAN_V2_MODEL_ID,
    CacheKey,
    VectorError,
    validate_vector,
)
from app.modernization.policy_documents import (
    CHUNKING_VERSION,
    COVERAGE_LINE,
    DECLARATIONS_ITEM,
    DEDUCTIBLE_LINE,
    ENDORSEMENT,
    FORM,
    FORM_DETAIL,
    PREMIUM,
    Ambiguous,
    NoDocument,
    Passage,
    Resolution,
    Resolved,
    passages_for,
)
from app.modernization.policy_privacy import PRIVACY_RULES_VERSION, OutboundText, PrivacyBoundary
from app.modernization.vector_cache import CacheKeyMismatchError, VectorCache, text_hash

logger = logging.getLogger("loss_desk.policy_search")

INDEX_VERSION = f"{CHUNKING_VERSION}+{PRIVACY_RULES_VERSION}+{EMBEDDING_INPUT_VERSION}"
CACHE_KEY = CacheKey(TITAN_V2_MODEL_ID, DIMENSIONS, NORMALIZE, INDEX_VERSION)
CONFIG_PATH = Path(__file__).with_name("policy_retrieval_config.json")

Method = Literal["bm25", "dense", "hybrid"]

NO_MATCH_MESSAGE = "No matching passage found in policy document {doc_id}"
KEYWORD_ONLY_NOTICE = (
    "Meaning-based search is unavailable, so these results come from keyword search only."
)
PRIVACY_NOTICE = (
    "The question contained personal details or a reference, so it was not sent to the "
    "search service. These results come from keyword search on our servers only."
)
TOO_LONG_NOTICE = (
    "The question is too long to send to the search service. These results come from "
    "keyword search on our servers only."
)
CHECK_UNAVAILABLE_NOTICE = (
    "The personal-details check is unavailable, so the question was not sent to the "
    "search service. These results come from keyword search on our servers only."
)
# Why the privacy boundary kept a question local -> what the adjuster is told.
_LOCAL_NOTICES = {
    "too_long": TOO_LONG_NOTICE,
    "identities_unavailable": CHECK_UNAVAILABLE_NOTICE,
}

# Reasons the query vector was not used (logged and shown as a notice, never as text).
MODEL_MISMATCH = "model_mismatch"
NO_EMBEDDER = "embeddings_unavailable"
CACHE_UNREADABLE = "cache_unreadable"  # a read error, unlike a miss, never embeds (R03)
# Some embedding-eligible passages of the document have no cached vector (trainer review).
CACHE_INCOMPLETE = "cache_incomplete"


class ConfigNotFrozenError(RuntimeError):
    """The held-out evaluation needs a frozen configuration for the current cache key."""


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    status: str
    k: int
    bm25_threshold: float
    dense_threshold: float
    rrf_k: int = 60
    cache_key: dict[str, str] | None = None
    frozen_on: str | None = None
    rationale: str = ""
    # BM25 threshold when hybrid search degrades to keywords (no usable query vector).
    # None keeps ``bm25_threshold``. The hybrid threshold is tuned alongside dense, so
    # keyword-only mode uses the standalone BM25 threshold tuned on its own (T4 M2).
    keyword_bm25_threshold: float | None = None

    @property
    def keyword_threshold(self) -> float:
        if self.keyword_bm25_threshold is None:
            return self.bm25_threshold
        return self.keyword_bm25_threshold

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> RetrievalConfig:
        data = json.loads(path.read_text(encoding="utf-8"))
        config = cls(
            status=str(data["status"]),
            k=int(data["k"]),
            bm25_threshold=float(data["bm25_threshold"]),
            dense_threshold=float(data["dense_threshold"]),
            rrf_k=int(data.get("rrf_k", 60)),
            cache_key=data.get("cache_key"),
            frozen_on=data.get("frozen_on"),
            rationale=str(data.get("rationale", "")),
            keyword_bm25_threshold=(
                None
                if data.get("keyword_bm25_threshold") is None
                else float(data["keyword_bm25_threshold"])
            ),
        )
        if config.k < 1 or config.rrf_k < 1:
            raise ValueError("K and the RRF constant must be positive")
        return config

    def require_frozen(self, key: CacheKey = CACHE_KEY) -> None:
        """Refuse a held-out run unless K and thresholds are frozen for this cache key."""
        if self.status != "frozen" or not self.frozen_on:
            raise ConfigNotFrozenError("K and the thresholds are not frozen yet")
        if self.cache_key != key.as_dict():
            raise ConfigNotFrozenError("the frozen configuration is for another cache key")


# BM25 --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by for from has have i in is it its my of on or our that the "
    "their this to was we were what when where which who will with you your me us do does "
    "did if any".split()
)


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS]


def bm25_scores(
    query: str, passages: tuple[Passage, ...], *, k1: float = 1.2, b: float = 0.75
) -> dict[str, float]:
    """BM25 over one document's passages, with a non-negative IDF."""
    docs = {p.passage_id: tokenize(p.retrieval_text) for p in passages}
    terms = set(tokenize(query))
    if not docs or not terms:
        return {p.passage_id: 0.0 for p in passages}
    n = len(docs)
    average = sum(len(t) for t in docs.values()) / n or 1.0
    frequency = Counter(term for tokens in docs.values() for term in set(tokens))
    idf = {t: math.log(1 + (n - frequency[t] + 0.5) / (frequency[t] + 0.5)) for t in terms}
    scores: dict[str, float] = {}
    for passage_id, tokens in docs.items():
        counts = Counter(tokens)
        length_norm = k1 * (1 - b + b * len(tokens) / average)
        scores[passage_id] = sum(
            idf[t] * counts[t] * (k1 + 1) / (counts[t] + length_norm) for t in terms if counts[t]
        )
    return scores


# Results ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScoredPassage:
    passage: Passage
    bm25: float
    dense: float | None
    rrf: float
    passed: bool


@dataclass(frozen=True, slots=True)
class RelatedPassage:
    passage: Passage
    label: str
    linked_from: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    state: Literal["results", "no_match", "no_document", "ambiguous"]
    doc_id: str | None
    method: Method
    passages: tuple[ScoredPassage, ...] = ()
    related: tuple[RelatedPassage, ...] = ()
    # The full fused ranking before the threshold, for the evaluation harness.
    ranking: tuple[ScoredPassage, ...] = ()
    keyword_only: bool = False
    fallback_reason: str = ""
    message: str = ""
    notice: str = ""
    elapsed_ms: float = 0.0
    # The embedding model asked for the question vector ("" when none was asked) and
    # how long getting that vector took, cache lookup included (T3 AC10 log fields).
    embedding_model: str = ""
    embedding_ms: float = 0.0


def rrf_rank(
    bm25: dict[str, float], dense: dict[str, float], *, rrf_k: int
) -> list[tuple[str, float]]:
    """Fuse two rankings. A zero BM25 score adds nothing; ties go by passage_id."""
    fused: dict[str, float] = {}
    keyword = sorted((pid for pid, s in bm25.items() if s > 0), key=lambda p: (-bm25[p], p))
    for rank, pid in enumerate(keyword, start=1):
        fused[pid] = fused.get(pid, 0.0) + 1 / (rrf_k + rank)
    semantic = sorted(dense, key=lambda p: (-dense[p], p))
    for rank, pid in enumerate(semantic, start=1):
        fused[pid] = fused.get(pid, 0.0) + 1 / (rrf_k + rank)
    return sorted(fused.items(), key=lambda item: (-item[1], item[0]))


_FORM_CODE_RE = re.compile(r"^(?P<code>JV-[A-Z]{2} [A-Z0-9]+(?: [A-Z]{2})?) \(\d{2}/\d{2}\)")
# The declarations side of a T1 link; everything else is policy wording.
_DECLARATIONS_KINDS = frozenset(
    {DECLARATIONS_ITEM, COVERAGE_LINE, DEDUCTIBLE_LINE, FORM, FORM_DETAIL, PREMIUM}
)
_NOUNS = {
    DECLARATIONS_ITEM: "declarations line",
    COVERAGE_LINE: "coverage line",
    DEDUCTIBLE_LINE: "deductible line",
    FORM: "form line",
    FORM_DETAIL: "form limit line",
    PREMIUM: "premium line",
    ENDORSEMENT: "endorsement",
}


def _noun(passage: Passage) -> str:
    return _NOUNS.get(passage.kind, "provision")


def _endorsement_name(passage: Passage) -> str:
    found = _FORM_CODE_RE.match(passage.body)
    if found:
        return f"Endorsement {found.group('code')}"
    # State amendatory endorsements carry no form code in each clause; their section
    # heading names them ("Oregon amendatory endorsement").
    heading = passage.heading_path[-1] if passage.heading_path else ""
    return heading[:1].upper() + heading[1:] if heading else "Attached endorsement"


def related_label(source: Passage, target: Passage) -> str:
    """Fixed server wording for a passage linked to a shown one.

    Names what the linked passage is and which shown passage it belongs to, from the
    passage kinds only: never model text, never a coverage decision.
    """
    if target.kind == ENDORSEMENT:
        return f"{_endorsement_name(target)} applies to this {_noun(source)}"
    if target.kind in _DECLARATIONS_KINDS:
        return f"Declarations {_noun(target)} for this {_noun(source)}"
    return f"Policy provision for this {_noun(source)}"


def expand_related(
    shown: list[Passage], document_passages: tuple[Passage, ...]
) -> list[RelatedPassage]:
    """Linked passages for the shown ones, both directions, without repeats."""
    by_id = {p.passage_id: p for p in document_passages}
    seen = {p.passage_id for p in shown}
    added: list[RelatedPassage] = []
    for source in shown:
        targets = [by_id.get(pid) for pid in source.related]
        targets += [p for p in document_passages if source.passage_id in p.related]
        for target in targets:
            if target is None or target.passage_id in seen:
                continue
            seen.add(target.passage_id)
            added.append(RelatedPassage(target, related_label(source, target), source.passage_id))
    return added


# Search -----------------------------------------------------------------------


@dataclass
class PolicySearcher:
    boundary: PrivacyBoundary
    config: RetrievalConfig
    cache: VectorCache | None = None
    embedder: Embedder | None = None
    key: CacheKey = CACHE_KEY
    pseudonymize: Callable[[str], str] | None = None
    clock: Callable[[], float] = time.perf_counter
    # Questions may be checked against more known identities than passages (P06: the
    # live policy mirror). Passages always use ``boundary``, so cache hashes never move.
    question_boundary: PrivacyBoundary | None = None
    _doc_vectors: dict[str, dict[str, tuple[float, ...]]] = field(default_factory=dict)
    _incomplete_docs: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        # F06: an already-open cache built for another model, size or index version is
        # refused, so its vectors are never mixed into this searcher's rankings. A
        # document's vectors are kept once all of them are read; an incomplete set is
        # read again on the next search, so hybrid search returns once it is filled.
        if self.cache is not None and self.cache.key.as_dict() != self.key.as_dict():
            raise CacheKeyMismatchError("the cache was built for another cache key")

    @property
    def _questions(self) -> PrivacyBoundary:
        return self.question_boundary or self.boundary

    def document_vectors(self, passages: tuple[Passage, ...]) -> dict[str, tuple[float, ...]]:
        """Cached vectors for the document's eligible passages, validated on load.

        All or nothing: when any embedding-eligible passage has no cached vector, the
        result is empty, so the search runs as keyword search with its notice instead
        of hybrid search with those passages silently left out. Only embedding-eligible
        passages count; local-only passages never have vectors.
        """
        if not passages or self.cache is None:
            return {}
        doc_id = passages[0].doc_id
        if doc_id not in self._doc_vectors:
            hashes: dict[str, str] = {}
            for passage in passages:
                outbound = self.boundary.passage_input(passage)
                if outbound.text is not None:
                    hashes[passage.passage_id] = text_hash(outbound.text)
            try:
                stored = self.cache.get_many(hashes.values())
            except sqlite3.Error:  # P05: an unreadable cache means keyword search
                logger.warning("policy_search cache=unreadable; keyword results only")
                return {}
            except CacheKeyMismatchError:  # the file was replaced by another key's cache
                self._incomplete_docs.discard(doc_id)
                logger.warning("policy_search cache=key_mismatch; keyword results only")
                return {}
            vectors = {pid: stored[digest] for pid, digest in hashes.items() if digest in stored}
            if len(vectors) < len(hashes):
                # Not kept, so the next search reads the cache again (recovery). No
                # vector at all is a document not ingested (NO_EMBEDDER, as before).
                if not vectors:
                    self._incomplete_docs.discard(doc_id)
                    return {}
                self._incomplete_docs.add(doc_id)
                logger.warning(
                    "policy_search cache=incomplete cached=%d eligible=%d; keyword results only",
                    len(vectors),
                    len(hashes),
                )
                return {}
            self._incomplete_docs.discard(doc_id)
            self._doc_vectors[doc_id] = vectors
        return self._doc_vectors[doc_id]

    def query_vector(self, question: str) -> tuple[tuple[float, ...] | None, str]:
        """The question's vector from the cache or the embedder, or (None, reason)."""
        return self._vector_for(self._questions.question_input(question))

    def _vector_for(self, outbound: OutboundText) -> tuple[tuple[float, ...] | None, str]:
        if outbound.text is None:
            return None, PRIVACY_BLOCKED
        if self.cache is not None:
            try:
                stored = self.cache.get(text_hash(outbound.text))
            except sqlite3.Error:  # P05, R03: keyword results, no external call
                logger.warning("policy_search cache=unreadable; keyword results only")
                return None, CACHE_UNREADABLE
            except CacheKeyMismatchError:  # replaced by another key's cache: no call
                logger.warning("policy_search cache=key_mismatch; keyword results only")
                return None, MODEL_MISMATCH
            if stored is not None:
                return stored, ""
        if self.embedder is None:
            return None, NO_EMBEDDER
        if (self.embedder.model_id, self.embedder.dimensions) != (
            self.key.model_id,
            self.key.dimensions,
        ):
            return None, MODEL_MISMATCH
        result = self.embedder.embed(outbound.text)
        if result.fallback_used:
            return None, result.fallback_reason or NO_EMBEDDER
        if result.model != self.key.model_id:
            return None, MODEL_MISMATCH
        try:
            return validate_vector(result.vector, self.key.dimensions), ""
        except VectorError:
            return None, MODEL_MISMATCH

    def search(
        self,
        resolution: Resolution,
        question: str,
        *,
        method: Method = "hybrid",
        k: int | None = None,
        claim_number: str = "",
        log: bool = True,
    ) -> SearchResult:
        """Rank one resolved document's passages for a question.

        ``log=False`` is for callers that write their own single record per question
        (the T3 panel), so a question is never logged twice.
        """
        started = self.clock()
        if isinstance(resolution, NoDocument):
            return SearchResult("no_document", None, method, message=resolution.message)
        if isinstance(resolution, Ambiguous):
            return SearchResult("ambiguous", None, method, message=resolution.message)
        assert isinstance(resolution, Resolved)
        # F05: identity-only declarations rows are never results, and the keyword query
        # has identifying values removed, so naming the holder cannot rank those rows.
        passages = tuple(p for p in passages_for(resolution) if not self.boundary.identity_row(p))
        doc_id = resolution.document.doc_id
        limit = self.config.k if k is None else k

        keyword = {}
        if method != "dense":
            keyword = bm25_scores(self._questions.keyword_query(question), passages)
        dense: dict[str, float] = {}
        reason = ""
        kept_local = ""
        embedding_model = ""
        embedding_ms = 0.0
        # P04: without passage vectors for this document a query vector is useless, so
        # the question is not sent at all.
        if method != "bm25":
            outbound = self._questions.question_input(question)
            kept_local = outbound.reason if outbound.text is None else ""
            document_vectors = self.document_vectors(passages)
        if method == "bm25":
            pass
        elif outbound.text is None:
            reason = PRIVACY_BLOCKED
        elif not document_vectors:
            reason = CACHE_INCOMPLETE if doc_id in self._incomplete_docs else NO_EMBEDDER
        else:
            vector_started = self.clock()
            vector, reason = self._vector_for(outbound)
            if outbound.text is not None:
                embedding_model = self.key.model_id
                embedding_ms = round((self.clock() - vector_started) * 1000, 3)
            if vector is not None:
                for pid, stored in document_vectors.items():
                    dense[pid] = sum(a * b for a, b in zip(vector, stored, strict=True))
        if method != "bm25" and not dense and not reason:
            reason = NO_EMBEDDER  # the question has a vector but the document has none
        # Hybrid without a usable query vector degrades to keyword search, with a notice.
        keyword_only = method == "hybrid" and not dense

        # Every search without dense scores uses the keyword-only threshold: hybrid with
        # no query vector, and the BM25 method the panel uses during its cooldown (final
        # review M02). The hybrid BM25 threshold applies only next to dense similarity.
        # Without a keyword threshold in the configuration, both stay bm25_threshold.
        bm25_threshold = (
            self.config.keyword_threshold
            if keyword_only or method == "bm25"
            else self.config.bm25_threshold
        )
        by_id = {p.passage_id: p for p in passages}
        ranking: list[ScoredPassage] = []
        for pid, fused in rrf_rank(keyword, dense, rrf_k=self.config.rrf_k):
            bm = keyword.get(pid, 0.0)
            sim = dense.get(pid)
            passed = bm >= bm25_threshold and bm > 0
            if sim is not None and sim >= self.config.dense_threshold:
                passed = True
            ranking.append(ScoredPassage(by_id[pid], bm, sim, fused, passed))
        shown = [s for s in ranking if s.passed][:limit]
        related = expand_related([s.passage for s in shown], passages)

        notice = ""
        if keyword_only and reason == PRIVACY_BLOCKED:
            notice = _LOCAL_NOTICES.get(kept_local, PRIVACY_NOTICE)
        elif keyword_only:
            notice = KEYWORD_ONLY_NOTICE
        elapsed = (self.clock() - started) * 1000
        state: Literal["results", "no_match"] = "results" if shown else "no_match"
        result = SearchResult(
            state=state,
            doc_id=doc_id,
            method=method,
            passages=tuple(shown),
            related=tuple(related),
            ranking=tuple(ranking),
            keyword_only=keyword_only,
            fallback_reason=reason,
            message="" if shown else NO_MATCH_MESSAGE.format(doc_id=doc_id),
            notice=notice,
            elapsed_ms=round(elapsed, 3),
            embedding_model=embedding_model,
            embedding_ms=embedding_ms,
        )
        if log:
            self._log(result, claim_number)
        return result

    def _log(self, result: SearchResult, claim_number: str) -> None:
        claim = self.pseudonymize(claim_number) if (claim_number and self.pseudonymize) else "-"
        # Metadata only: no question, no passage text, no claim or policy number.
        logger.info(
            "policy_search claim=%s method=%s state=%s keyword_only=%s reason=%s "
            "shown=%d related=%d elapsed_ms=%.1f",
            claim,
            result.method,
            result.state,
            result.keyword_only,
            result.fallback_reason or "-",
            len(result.passages),
            len(result.related),
            result.elapsed_ms,
        )
