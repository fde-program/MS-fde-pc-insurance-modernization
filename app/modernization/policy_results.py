"""Policy-wording results for the claim page (T3, spec version 2: retrieval only).

Turns a T2 search result into what the panel shows. Nothing here writes text from a
model: every string is either the document's own wording or a fixed server label,
notice or state message defined in this module or in T2.

- Amount labels (W2-CR7): a shown passage with an amount says it comes from the policy
  document. A declarations row whose own line in the claim's frozen coverage is "Not
  migrated" (read line by line through ``coverage_view()``) says so.
- Missing amounts are checked, never inferred from retrieval: for a question that asks
  for an amount of a known type, the resolved document's declarations rows of that
  type, the passages linked to them and the provisions of that type are checked. Only
  when none states an amount does the panel say it is not stated.
- The search document always comes from the resolver; the question never selects it.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from app.config import FIXTURES_DIR, Settings
from app.legacy.coverage import coverage_view
from app.modernization.embeddings import build_embedder
from app.modernization.policy_documents import (
    COVERAGE_LINE,
    DEDUCTIBLE_LINE,
    FORM_DETAIL,
    Ambiguous,
    NoDocument,
    Passage,
    PolicyCatalog,
    Resolution,
    Resolved,
    passages_for,
)
from app.modernization.policy_privacy import (
    MAX_RAW_QUESTION_CHARS,
    PrivacyBoundary,
    build_identities,
    default_boundary,
    fixture_mirror_identities,
)
from app.modernization.policy_retrieval import (
    CACHE_KEY,
    PolicySearcher,
    RetrievalConfig,
    SearchResult,
    expand_related,
)
from app.modernization.vector_cache import CacheKeyMismatchError, VectorCache

logger = logging.getLogger("loss_desk.policy_search")

DOCUMENT_LABEL = "From the policy document"
NOT_MIGRATED_LABEL = "From the policy document, not the claim's recorded coverage (Not migrated)"
DECISION_NOTICE = (
    "Policy wording only. These passages are quoted from the policy document; the "
    "adjuster decides how the policy applies to this claim."
)
COOLDOWN_NOTICE = (
    "A policy question was just searched for this claim, so meaning-based search is "
    "paused for a few seconds. These results come from keyword search on our servers only."
)
EMPTY_QUESTION_MESSAGE = "Enter a question about the policy wording."
QUESTION_TOO_LONG_MESSAGE = (
    f"The question is too long. Use at most {MAX_RAW_QUESTION_CHARS:,} characters; "
    "nothing was searched."
)
MISSING_STATEMENT = "The {amount} is not stated in policy document {doc_id}"
AMOUNT_CHECK_LABEL = "Found by the amount check: {amount}"
GENERAL_AMOUNT_LABEL = "Found by the amount check: {general} (no separate {amount} is stated)"
POLICY_COOLDOWN_SECONDS = 15

PanelState = Literal["idle", "results", "no_match", "no_document", "ambiguous"]
Role = Literal["ranked", "amount_check", "related"]

# Declarations rows that carry a coverage or deductible amount.
ROW_KINDS = frozenset({COVERAGE_LINE, DEDUCTIBLE_LINE, FORM_DETAIL})


# Amount types -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AmountType:
    key: str
    name: str  # used in the missing statement: "The <name> is not stated ..."
    kind: Literal["limit", "deductible"]
    row_label: re.Pattern[str]  # the declarations row label, letter prefix removed
    question: re.Pattern[str]  # names the type in a question
    lines: frozenset[str] = frozenset({"HO", "PA"})  # lines of business it exists in
    # A provision (or linked passage) of this type that states an amount. Most limits
    # have none: provisions refer to "the Coverage A limit", they do not state it.
    provision: re.Pattern[str] | None = None
    # The matching line in coverage_view() of the frozen snapshot, if any.
    coverage_label: str | None = None
    # A separate deductible that, when the document declares none, leaves the general
    # one as the deductible stated for that loss (shown, and the separate one is "not
    # stated"). Only the server's fixed rule; never a coverage decision.
    general: str | None = None


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


HO, PA = frozenset({"HO"}), frozenset({"PA"})
_NEVER = _re(r"(?!)")

AMOUNT_TYPES: tuple[AmountType, ...] = (
    AmountType(
        "dwelling",
        "dwelling limit",
        "limit",
        _re(r"^dwelling$"),
        _re(r"\bdwelling\b|\bhouse\b|\bcoverage a\b"),
        HO,
        coverage_label="Dwelling",
    ),
    AmountType(
        "other_structures",
        "other structures limit",
        "limit",
        _re(r"^other structures$"),
        _re(r"\bother structures?\b|\bcoverage b\b"),
        HO,
        coverage_label="Other structures",
    ),
    AmountType(
        "personal_property",
        "personal property limit",
        "limit",
        _re(r"^personal property$"),
        _re(r"\bpersonal property\b|\bcontents\b|\bbelongings\b|\bcoverage c\b"),
        HO,
    ),
    AmountType(
        "loss_of_use",
        "loss of use limit",
        "limit",
        _re(r"^loss of use$"),
        _re(r"\bloss of use\b|\bliving expenses?\b|\bcoverage d\b"),
        HO,
    ),
    AmountType(
        "liability",
        "liability limit",
        "limit",
        _re(r"^(?:personal )?liability\b"),
        _re(r"\bliability\b"),
        coverage_label="Personal auto liability",
    ),
    AmountType(
        "medical_payments",
        "medical payments limit",
        "limit",
        _re(r"^medical payments\b"),
        _re(r"\bmedical payments?\b"),
    ),
    AmountType(
        "uninsured_motorists",
        "uninsured motorists limit",
        "limit",
        _re(r"^uninsured motorists?\b"),
        _re(r"\buninsured (?:motorists?|drivers?)\b"),
        PA,
    ),
    AmountType(
        "water_backup_limit",
        "water backup limit",
        "limit",
        _re(r"^water backup limit$"),
        _re(r"\bwater ?back ?up\b|\bbacks? up\b|\bsewers?\b|\bsewage\b|\bsump\b"),
        HO,
    ),
    AmountType(
        "business_property_limit",
        "business property limit",
        "limit",
        _NEVER,
        _re(r"\bbusiness (?:property|equipment|items?|inventory|stock)\b"),
        HO,
        provision=_re(r"\bbusiness property\b"),
    ),
    AmountType(
        "mold_limit",
        "mold limit",
        "limit",
        _re(r"^mold\b"),
        _re(r"\bmold\b"),
        HO,
        provision=_re(r"\bmold\b"),
    ),
    AmountType(
        "all_perils_deductible",
        "all-perils deductible",
        "deductible",
        _re(r"^all perils$"),
        _re(
            r"\ball[- ]perils?\b|\baop\b"
            r"|\b(?:regular|standard|normal|base|general|main|usual|ordinary) deductible"
        ),
        HO,
        coverage_label="All perils deductible",
    ),
    AmountType(
        "wind_hail_deductible",
        "windstorm or hail deductible",
        "deductible",
        _re(r"^windstorm or hail$"),
        # "storm" alone is not wind or hail ("snow storm", R02).
        _re(r"\bwind(?:storm)?s?\b|\bhail(?:storm)?s?\b|\b(?:wind|hail|thunder) storms?\b"),
        HO,
        provision=_re(
            r"\bwindstorm or hail\b[^.]*\bdeductible\b|\bdeductible\b[^.]*\bwindstorm or hail\b"
        ),
        general="all_perils_deductible",
    ),
    AmountType(
        "water_backup_deductible",
        "water backup deductible",
        "deductible",
        _re(r"^water backup$"),
        _re(r"\bwater ?back ?up\b|\bbacks? up\b|\bsewers?\b|\bsewage\b|\bsump\b"),
        HO,
        general="all_perils_deductible",
    ),
    AmountType(
        "earthquake_deductible",
        "earthquake deductible",
        "deductible",
        _re(r"^earthquake\b"),
        _re(r"\bearthquakes?\b"),
        HO,
        provision=_re(r"\bearthquake\b[^.]*\bdeductible\b|\bdeductible\b[^.]*\bearthquake\b"),
    ),
    AmountType(
        "collision_deductible",
        "collision deductible",
        "deductible",
        _re(r"^collision deductible$"),
        _re(
            r"(?<!than )\bcollision\b|\bcollided\b|\bcrash(?:ed)?\b|\brear[- ]ended\b"
            r"|\b(?:another|other) (?:car|vehicle|driver)\b|\bhit (?:by|the|my) (?:car|bumper)\b"
        ),
        PA,
        coverage_label="Collision deductible",
    ),
    AmountType(
        "other_than_collision_deductible",
        "other than collision deductible",
        "deductible",
        _re(r"^other than collision deductible$"),
        _re(r"\bother than collision\b|\bcomprehensive\b"),
        PA,
    ),
)
_TYPES = {t.key: t for t in AMOUNT_TYPES}

# Amount intent, separate from the amount type (B02): a coverage name alone is not a
# question about an amount ("Which losses are uninsured?").
#
# The question is free text of any length, so intent is found by one linear pass over
# its words, not by regular expressions searched across the text (CodeQL
# py/polynomial-redos). The word sets give the same answers as the earlier patterns:
# a whole word, in any case, plus "how much" (one space) and any "$".
_DEDUCTIBLE_WORDS = frozenset({"deductible", "deductibles"})
_LIMIT_WORDS = frozenset({"limit", "limits", "cap", "caps", "maximum", "max"})
_LIMIT_INTENT_WORDS = _LIMIT_WORDS | {"amount", "amounts", "dollar", "dollars"}
_AMOUNT_WORDS = _LIMIT_INTENT_WORDS | _DEDUCTIBLE_WORDS
_TOKEN = re.compile(r"\w+")
# re.IGNORECASE also matches these non-ASCII letters to ASCII ones; kept so that word
# matching is unchanged.
_ASCII_FOLD = str.maketrans({"\u0130": "i", "\u0131": "i", "\u017f": "s", "\u212a": "k"})
# Characters [a-z'] matches under re.IGNORECASE.
_QUALIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'") | {
    "\u0130",
    "\u0131",
    "\u017f",
    "\u212a",
}


@dataclass(frozen=True, slots=True)
class _Word:
    text: str  # folded to lowercase ASCII where the original pattern would match
    start: int
    end: int


def _words(question: str) -> list[_Word]:
    return [
        _Word(m.group().translate(_ASCII_FOLD).lower(), m.start(), m.end())
        for m in _TOKEN.finditer(question)
    ]


def _has_how_much(question: str, words: list[_Word]) -> bool:
    return any(
        a.text == "how" and b.text == "much" and question[a.end : b.start] == " "
        for a, b in zip(words, words[1:], strict=False)
    )


def _limit_word_spans(words: list[_Word]) -> list[tuple[int, int]]:
    return [(w.start, w.end) for w in words if w.text in _LIMIT_WORDS]


# Words that may sit between a coverage name and its limit word ("the dwelling and
# other structures limits", "the limit for business property") (R02).
_CONNECTORS = frozenset(
    "a an and or the my our your this of for on to under is are what whats s "
    "policy policys coverage total combined per".split()
)
# Words before or after "deductible" that do not name a particular deductible.
_GENERIC_QUALIFIERS = _CONNECTORS | frozenset(
    "is it me what which any current home house homeowners claim deductible".split()
)
_WORD = re.compile(r"[a-z]+")
# The qualifier after "deductible" ("deductible for hail"). The qualifier before it
# ("hail deductible") is found by _qualifiers_before, without a regular expression.
_DEDUCTIBLE_QUALIFIER_AFTER = _re(
    r"\bdeductibles?\s+(?:for|on)\s+(?:(?:a|an|the|my|our)\s+)?([a-z']+)"
)
_ROW_PREFIX = re.compile(r"^[A-Z]\.\s+")
_LINE_RE = re.compile(r"^JVM-DOC-(?P<line>[A-Z]{2})-")


def document_line(doc_id: str) -> str | None:
    """Line of business from the document id ("HO" or "PA")."""
    found = _LINE_RE.match(doc_id)
    return found.group("line") if found else None


def asks_for_amount(question: str) -> bool:
    words = _words(question)
    return (
        "$" in question
        or any(w.text in _AMOUNT_WORDS for w in words)
        or _has_how_much(question, words)
    )


def amount_types_for(question: str, line: str | None = None) -> tuple[AmountType, ...]:
    """Every amount type a question asks for; empty when none can be identified.

    - Limits need a limit word ("limit", "how much", "cap", "$"...) and a coverage name.
      Where an explicit limit word ("limit", "cap", "maximum") is present, only names
      attached to it count ("Does mold affect my dwelling limit?" asks about dwelling).
      In a question about a deductible, "how much" belongs to the deductible (R02).
    - Deductibles need the word "deductible" and a qualifier ("hail", "collision"...).
    - An unqualified "deductible" means the document's general deductible only where
      that is unambiguous: all perils on a homeowners policy, collision on an auto
      policy when the question describes a collision. A deductible qualified by a word
      no type knows ("flood deductible") is not unqualified. Otherwise nothing is
      checked, so nothing is called missing.
    - With ``line``, types that do not exist in that line of business are left out.
    """
    if not asks_for_amount(question):
        return ()
    words = _words(question)
    deductible = any(w.text in _DEDUCTIBLE_WORDS for w in words)
    explicit_limit = any(w.text in _LIMIT_WORDS for w in words)
    soft_limit = not deductible and (
        "$" in question
        or any(w.text in _LIMIT_INTENT_WORDS for w in words)
        or _has_how_much(question, words)
    )
    types = [t for t in AMOUNT_TYPES if line is None or line in t.lines]
    limits = [t for t in types if t.kind == "limit" and t.question.search(question)]
    if explicit_limit:
        attached = _attached_limits(question, limits, _limit_word_spans(words))
        limits = attached if attached or not soft_limit else limits
    elif not soft_limit:
        limits = []
    found = list(limits)
    if deductible:
        found += [t for t in types if t.kind == "deductible" and t.question.search(question)]
        if not any(t.kind == "deductible" for t in found) and line == "HO":
            if not _names_unknown_deductible(question):
                found.append(_TYPES["all_perils_deductible"])
    return tuple(sorted(found, key=AMOUNT_TYPES.index))


def _attached_limits(
    question: str, limits: list[AmountType], words: list[tuple[int, int]]
) -> list[AmountType]:
    """The limit types whose name is joined to a limit word only by connector words.

    ``words`` are the spans of the limit words ("limit", "cap", ...) in the question.
    """
    names = [m.span() for t in limits for m in t.question.finditer(question)]

    def clean(start: int, end: int) -> bool:
        gap = question[start:end]
        for s, e in sorted(names, reverse=True):  # other coverage names may sit between
            if s >= start and e <= end:
                gap = gap[: s - start] + " " + gap[e - start :]
        return all(w in _CONNECTORS for w in _WORD.findall(gap.lower().replace("'", "")))

    attached = []
    for amount in limits:
        for match in amount.question.finditer(question):
            s, e = match.span()
            if any(clean(e, ws) if ws >= e else clean(we, s) for ws, we in words):
                attached.append(amount)
                break
    return attached


def _names_unknown_deductible(question: str) -> bool:
    """True when "deductible" is qualified by a word no amount type knows ("flood")."""
    words = _qualifiers_before(question) + [
        m.group(1) for m in _DEDUCTIBLE_QUALIFIER_AFTER.finditer(question)
    ]
    return any(w.lower().replace("'", "") not in _GENERIC_QUALIFIERS for w in words)


def _qualifiers_before(question: str) -> list[str]:
    """The words matched by ([a-z']+)[\\s-]+deductibles?\\b with finditer, in one pass.

    That pattern takes quadratic time on a long run of letters (CodeQL
    py/polynomial-redos). Walking back from each "deductible" gives the same words: the
    run of [a-z'] characters before the separators, never reaching into an earlier
    match, as finditer never overlaps matches.
    """
    found: list[str] = []
    last_end = 0
    for word in _words(question):
        if word.text not in _DEDUCTIBLE_WORDS:
            continue
        i = word.start
        while i > last_end and (question[i - 1].isspace() or question[i - 1] == "-"):
            i -= 1
        if i == word.start:  # no separator before "deductible"
            continue
        run_end = i
        while i > last_end and question[i - 1] in _QUALIFIER_CHARS:
            i -= 1
        if i < run_end:
            found.append(question[i:run_end])
            last_end = word.end
    return found


def row_label(passage: Passage) -> str:
    """The label of a declarations amount row ("A. Dwelling: $365,000" -> "Dwelling")."""
    if passage.kind not in ROW_KINDS or ": " not in passage.body:
        return ""
    return _ROW_PREFIX.sub("", passage.body.split(": ", 1)[0]).strip()


def row_type(passage: Passage) -> AmountType | None:
    label = row_label(passage)
    if not label:
        return None
    return next((t for t in AMOUNT_TYPES if t.row_label.search(label)), None)


@dataclass(frozen=True, slots=True)
class AmountCheck:
    amount: AmountType
    found: tuple[Passage, ...]
    checked: Passage | None  # the declarations passage linked from a missing statement
    # When a separate deductible is not stated: the general deductible's passages.
    general_found: tuple[Passage, ...] = ()

    @property
    def missing(self) -> bool:
        return not self.found


def _linked(passage: Passage, by_id: dict[str, Passage], passages: Iterable[Passage]):
    yield from (by_id[pid] for pid in passage.related if pid in by_id)
    yield from (p for p in passages if passage.passage_id in p.related)


def check_amount(passages: tuple[Passage, ...], amount: AmountType) -> AmountCheck:
    """Look for a stated amount of one type in the resolved document only.

    Checked, in order: the declarations rows of that type; every passage linked to them
    (endorsements and schedules) that is of that type; every provision of that type.
    A passage counts only when it states an amount.
    """
    by_id = {p.passage_id: p for p in passages}
    rows = [p for p in passages if row_type(p) is amount]
    found: dict[str, Passage] = {}

    def of_type(passage: Passage) -> bool:
        if passage.kind in ROW_KINDS:
            return row_type(passage) is amount
        return bool(amount.provision and amount.provision.search(passage.body))

    for row in rows:
        if row.has_amount:
            found.setdefault(row.passage_id, row)
        for linked in _linked(row, by_id, passages):
            if linked.has_amount and of_type(linked):
                found.setdefault(linked.passage_id, linked)
    if amount.provision is not None:
        for passage in passages:
            if passage.kind not in ROW_KINDS and passage.has_amount and of_type(passage):
                found.setdefault(passage.passage_id, passage)
                # A provision of the type may point at the row that states the amount.
                for linked in _linked(passage, by_id, passages):
                    if linked.has_amount and row_type(linked) is amount:
                        found.setdefault(linked.passage_id, linked)
    section = DEDUCTIBLE_LINE if amount.kind == "deductible" else COVERAGE_LINE
    checked = next((p for p in passages if p.kind == section), None)
    if checked is None:
        checked = next((p for p in passages if p.kind in ROW_KINDS), None)
    general_found: tuple[Passage, ...] = ()
    if not found and amount.general is not None:
        general_found = check_amount(passages, _TYPES[amount.general]).found
    return AmountCheck(amount, tuple(found.values()), checked, general_found)


# Panel ------------------------------------------------------------------------


def citation_url(claim_number: str, passage: Passage) -> str:
    """The T1 document view for this passage; the fragment only scrolls."""
    return (
        f"/claims/{claim_number}/policy-documents/{passage.doc_id}/passages/"
        f"{passage.passage_id}#p-{passage.passage_id}"
    )


def unmigrated_lines(snapshot: dict[str, Any]) -> frozenset[str]:
    """Labels of the frozen coverage lines that are "Not migrated", line by line."""
    view = coverage_view(snapshot)
    return frozenset(
        line.label for line in (*view.lines, *view.deductibles) if line.amount_usd is None
    )


def amount_label(passage: Passage, unmigrated: frozenset[str]) -> tuple[str, bool]:
    """(label, not_migrated) for a shown passage; ("", False) when it has no amount."""
    if not passage.has_amount:
        return "", False
    kind = row_type(passage)
    if kind is not None and kind.coverage_label in unmigrated:
        return NOT_MIGRATED_LABEL, True
    return DOCUMENT_LABEL, False


@dataclass(frozen=True, slots=True)
class PanelPassage:
    passage: Passage
    role: Role
    label: str  # fixed server label ("" for a ranked passage)
    amount_label: str
    not_migrated: bool
    citation: str


@dataclass(frozen=True, slots=True)
class MissingAmount:
    statement: str
    checked_url: str


@dataclass(frozen=True, slots=True)
class PolicyPanel:
    state: PanelState
    doc_id: str = ""
    selection_reason: str = ""
    boundary: bool = False
    message: str = ""
    notice: str = ""
    question: str = ""
    passages: tuple[PanelPassage, ...] = ()
    missing: tuple[MissingAmount, ...] = ()
    decision_notice: str = DECISION_NOTICE
    retrieval_state: str = ""  # T2's state before the amount check and expansion

    @property
    def can_ask(self) -> bool:
        return self.state not in ("no_document", "ambiguous")

    def own_text(self) -> list[str]:
        """Every string the server wrote for this panel (not the document's wording)."""
        texts = [self.decision_notice, self.selection_reason, self.message, self.notice]
        texts += [item.label for item in self.passages]
        texts += [item.amount_label for item in self.passages]
        texts += [item.statement for item in self.missing]
        return [text for text in texts if text]


def idle_panel(resolution: Resolution) -> PolicyPanel:
    if isinstance(resolution, NoDocument):
        return PolicyPanel("no_document", message=resolution.message)
    if isinstance(resolution, Ambiguous):
        return PolicyPanel("ambiguous", message=resolution.message)
    return PolicyPanel(
        "idle",
        doc_id=resolution.document.doc_id,
        selection_reason=resolution.reason,
        boundary=resolution.boundary,
    )


def build_panel(
    *,
    claim_number: str,
    resolution: Resolution,
    snapshot: dict[str, Any],
    question: str,
    result: SearchResult,
    boundary: PrivacyBoundary,
    notice: str = "",
) -> tuple[PolicyPanel, tuple[AmountCheck, ...]]:
    """The panel for one answered question, and the amount checks behind it."""
    base = idle_panel(resolution)
    if not isinstance(resolution, Resolved):
        return base, ()
    passages = tuple(p for p in passages_for(resolution) if not boundary.identity_row(p))
    unmigrated = unmigrated_lines(snapshot)

    def item(passage: Passage, role: Role, label: str = "") -> PanelPassage:
        text, not_migrated = amount_label(passage, unmigrated)
        return PanelPassage(
            passage, role, label, text, not_migrated, citation_url(claim_number, passage)
        )

    shown = [item(s.passage, "ranked") for s in result.passages]
    seen = {s.passage.passage_id for s in result.passages}
    line = document_line(resolution.document.doc_id)
    checks = tuple(check_amount(passages, t) for t in amount_types_for(question, line))
    found: list[Passage] = []

    def add_found(passage: Passage, label: str) -> None:
        if passage.passage_id in seen:
            return
        seen.add(passage.passage_id)
        found.append(passage)
        shown.append(item(passage, "amount_check", label))

    for check in checks:
        for passage in check.found:
            add_found(passage, AMOUNT_CHECK_LABEL.format(amount=check.amount.name))
        if check.general_found:
            general = _TYPES[check.amount.general or ""].name
            label = GENERAL_AMOUNT_LABEL.format(general=general, amount=check.amount.name)
            for passage in check.general_found:
                add_found(passage, label)
    related = list(result.related)
    related += expand_related(found, passages)
    for link in related:
        if link.passage.passage_id in seen:
            continue
        seen.add(link.passage.passage_id)
        shown.append(item(link.passage, "related", link.label))
    missing = tuple(
        MissingAmount(
            MISSING_STATEMENT.format(amount=check.amount.name, doc_id=resolution.document.doc_id),
            citation_url(claim_number, check.checked) if check.checked else "",
        )
        for check in checks
        if check.missing
    )
    # B04: the panel's state is what it shows. The retrieval state (for ranking metrics)
    # is kept separately; "no matching passage" is said only when nothing is shown.
    state: PanelState = "results" if shown else "no_match"
    panel = PolicyPanel(
        state,
        doc_id=base.doc_id,
        selection_reason=base.selection_reason,
        boundary=base.boundary,
        message="" if shown else result.message,
        retrieval_state=result.state,
        notice=notice or result.notice,
        question=question[:MAX_RAW_QUESTION_CHARS],
        passages=tuple(shown),
        missing=missing,
    )
    return panel, checks


def build_searcher(settings: Settings, catalog: PolicyCatalog) -> PolicySearcher:
    """The app's searcher: shared boundary, committed config, read-only cache.

    - The cache is opened read-only and never created, reset or written here; without a
      usable cache, dense search has no passage vectors and the panel uses keywords.
    - An embedder exists only when the FDE gateway is configured (T2 routing), so
      without one no client is ever created.
    """
    boundary = default_boundary(catalog)
    try:
        cache = VectorCache.open_read_only(settings.policy_vector_cache_path, CACHE_KEY)
    except (CacheKeyMismatchError, sqlite3.Error):
        logger.warning("policy_search cache=unusable; keyword results only")
        cache = None
    embedder = None
    if settings.fde_gateway_base_url:
        embedder = build_embedder(settings, outbound_check=boundary.is_clean)
    return PolicySearcher(boundary, RetrievalConfig.load(), cache=cache, embedder=embedder)


def refresh_question_boundary(
    searcher: PolicySearcher, catalog: PolicyCatalog, mirror_rows: list[tuple[str, str]]
) -> None:
    """Add the live policy mirror's holder names and addresses to the question check (P06).

    Rebuilt only when the mirror's rows change. Passages keep the ingestion boundary, so
    no embedding input or cache hash changes.
    """
    rows = tuple(sorted(set(mirror_rows)))
    current = searcher.question_boundary
    if current is not None and getattr(current, "mirror_rows", None) == rows:
        return
    base = fixture_mirror_identities(FIXTURES_DIR / "polaris")
    combined = None if base is None else [*base, *rows]
    boundary = PrivacyBoundary(build_identities(catalog, combined))
    boundary.mirror_rows = rows  # type: ignore[attr-defined]
    searcher.question_boundary = boundary


def log_question(
    pseudonym: str, result: SearchResult | None, panel: PolicyPanel, *, reason: str = ""
) -> None:
    """One metadata-only record per question (T3 AC10).

    Never the claim number, question, passage text, policy number or holder details.
    """
    keyword = result is None or result.keyword_only or result.method == "bm25"
    logger.info(
        "policy_question claim=%s model=%s embedding_ms=%.1f mode=%s shown=%d "
        "missing=%d outcome=%s retrieval=%s reason=%s",
        pseudonym,
        (result.embedding_model if result else "") or "-",
        result.embedding_ms if result else 0.0,
        "keyword" if keyword else "hybrid",
        len(panel.passages),
        len(panel.missing),
        panel.state,
        panel.retrieval_state or "-",
        reason or (result.fallback_reason if result else "") or "-",
    )
