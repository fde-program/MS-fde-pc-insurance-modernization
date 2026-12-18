"""Privacy boundary for every Week 2 call that leaves our servers (T2 AC5; reused by T3).

One module decides what may be embedded:

- Documents: default-deny. Only allow-listed passage kinds and declarations fields are
  sent; everything else stays local (searchable by keyword, citable, never embedded).
- Questions: scrubbed of references, contact details, every policyholder name and
  address known to the catalog or the policy mirror, street addresses and vehicle
  references; length-limited; then checked again. Anything left fails closed: no
  external call, local keyword results only. A known surname left in any case is
  such a leftover, with no exceptions for surnames that are also ordinary words.

``PrivacyBoundary.is_clean`` is the final check the embedding adapter runs on every
outgoing text. Values found are never logged or returned, only their category.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from app.modernization.claim_brief_model import EMAIL_RE, PHONE_RE
from app.modernization.policy_documents import (
    CONDITION,
    COVERAGE_LINE,
    DECLARATIONS_ITEM,
    DEDUCTIBLE_LINE,
    DEFINITION,
    ENDORSEMENT,
    EXCLUSION,
    FORM,
    FORM_DETAIL,
    WORDING,
    Passage,
    PolicyCatalog,
)

# Bump when any rule below changes (allow-lists, patterns, limits). Part of the
# vector cache's index version, so a change re-embeds instead of mixing vectors.
PRIVACY_RULES_VERSION = "privacy-3"

MAX_QUESTION_CHARS = 300
# A question longer than this is not scrubbed and sent in part: it stays local.
MAX_RAW_QUESTION_CHARS = 2_000

# Passage kinds whose text may be embedded as a whole.
EMBEDDED_KINDS = frozenset(
    {COVERAGE_LINE, DEDUCTIBLE_LINE, FORM, WORDING, DEFINITION, EXCLUSION, CONDITION, ENDORSEMENT}
)
# Labelled rows of other kinds that may be embedded, by label. Everything else is local.
EMBEDDED_FIELDS = {
    DECLARATIONS_ITEM: frozenset({"Policy form"}),
    FORM_DETAIL: frozenset({"Water backup limit"}),
}
# Declarations rows that identify the policyholder, the policy or the vehicle. They are
# never embedded (W2-CR8); construction, roof year, premium, the policy period and
# scheduled items are also local-only under default-deny.
NEVER_SENT_FIELDS = frozenset(
    {
        "Policy number",
        "Named insured",
        "Residence premises",
        "Garaging address",
        "Covered auto",
        "Vehicle reference",
    }
)
# Declarations rows that only identify the policyholder, the policy or the vehicle.
# They are never search results (F05); other local-only rows (construction, roof year,
# policy period, covered auto description) stay searchable on the server.
IDENTITY_ROW_FIELDS = NEVER_SENT_FIELDS - {"Covered auto"}
_IDENTITY_FIELDS = {"Named insured": "name", "Residence premises": "address"}
_IDENTITY_FIELDS["Garaging address"] = "address"

# Every text is normalised before any rule runs: NFKC folds full-width and other
# compatibility characters (a full-width "JVM" becomes "JVM"), then Unicode dashes and
# spaces (the Week 1 separator set and more) become their ASCII forms. Rules below then
# only need ASCII separators.
_DASHES = "‐‑‒–—―−﹘﹣－"
_SPACES = "             "
_SPACES += "  　"
_TRANSLATE = str.maketrans({**dict.fromkeys(_DASHES, "-"), **dict.fromkeys(_SPACES, " ")})
_INVISIBLE_RE = re.compile("[­​‌‍⁠﻿]")


def normalize_text(text: str) -> str:
    return _INVISIBLE_RE.sub("", unicodedata.normalize("NFKC", text)).translate(_TRANSLATE)


SEP = r"[\s\-/_.]*"
# Any token that starts like an internal reference (policy, claim, document, evidence)
# or a legacy case reference, in any spacing or case.
REFERENCE_RE = re.compile(
    rf"\bJVM(?:{SEP}(?:[A-Z]{{2,3}}|\d+|A\d+)\b)+|\bJVM\w*|\bAS{SEP}400(?:{SEP}\d+\b)*", re.I
)
VEHICLE_RE = re.compile(
    r"\b[A-Z]{2,5}[\s\-_/.]*VEH[\s\-_/.]*\d+(?:[\s\-_/.]+\d+)*"
    r"|\b(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b",
    re.I,
)
STREET_TYPES = {
    "street": "st",
    "road": "rd",
    "avenue": "ave",
    "lane": "ln",
    "court": "ct",
    "drive": "dr",
    "boulevard": "blvd",
    "place": "pl",
    "terrace": "ter",
    "circle": "cir",
    "parkway": "pkwy",
    "highway": "hwy",
    "way": "wy",
    "row": "row",
    "bend": "bnd",
    "trail": "trl",
    "square": "sq",
}
# Questions only: local seven-digit numbers (555-0142) and any digit run introduced as a
# phone number, which the Week 1 pattern (ten digits with separators) does not cover.
LOCAL_PHONE_RE = re.compile(
    r"(?<![\w$.,])\d{3}[\s.-]\d{4}(?![\w-])"
    r"|\b(?:phone|tel|cell|mobile|call(?:\s+me)?(?:\s+(?:at|on))?)\W{0,3}\+?\d[\d\s().-]{5,}\d",
    re.I,
)
_STREET_TYPE_WORDS = sorted(set(STREET_TYPES) | set(STREET_TYPES.values()), key=len, reverse=True)
_STREET_TYPE_ALT = "|".join(_STREET_TYPE_WORDS)
STREET_RE = re.compile(
    rf"\b\d{{1,6}}[A-Z]?\s+(?:[A-Z][\w'-]*\.?\s+){{0,4}}(?:{_STREET_TYPE_ALT})\b\.?", re.I
)
# Broader than any scrub rule: a match after scrubbing means something identifying may
# remain, so the text stays local.
_RESIDUAL_RE = re.compile(r"JVM|AS\W{0,3}400|@|\d{7,}|VEH[\W_]{0,3}\d", re.I)
# Questions only (P01): a placeholder with text still attached ("[reference]-CL250902")
# means a reference was only partly removed, and a run of five or more digits that is
# not a dollar amount may be what is left of one. Either keeps the question local.
# Punctuation between the placeholder and the rest ("[reference].884219") counts too (R01).
_QUESTION_FRAGMENT_RE = re.compile(r"\[(?:reference|vehicle)\](?:[^\s.,;:!?)]|[^\w\s]+\w)")
# Only a decimal part ("1.50000") is exempt among digits after a dot (R01).
_QUESTION_DIGITS_RE = re.compile(r"(?<![$\d,])(?<!\d\.)\d{5,}")
_PLACEHOLDER_RE = re.compile(r"\[(?:reference|email|phone|vehicle|address|name)\]")
_TITLES = r"(?:mr|mrs|ms|miss|mx|dr)\.?"


@dataclass(frozen=True, slots=True)
class KnownIdentities:
    """Policyholder names and street addresses from the catalog and the policy mirror.

    ``complete`` is False when the mirror could not be read; questions then stay local.
    """

    names: tuple[str, ...]
    addresses: tuple[str, ...]
    complete: bool = True


@dataclass(frozen=True, slots=True)
class OutboundText:
    """The text that may be embedded, or None with the reason it stays local."""

    text: str | None
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.text is not None


def _split_names(value: str) -> list[str]:
    parts = re.split(r"\s+(?:and|&)\s+|;", value)
    return [p.strip() for p in parts if p.strip()]


def _street_part(address: str) -> str:
    return address.split(",", 1)[0].strip()


def catalog_identities(catalog: PolicyCatalog) -> tuple[set[str], set[str]]:
    names: set[str] = set()
    addresses: set[str] = set()
    for document in catalog.documents.values():
        for passage in document.passages:
            if passage.kind != DECLARATIONS_ITEM or ": " not in passage.body:
                continue
            label, value = passage.body.split(": ", 1)
            target = _IDENTITY_FIELDS.get(label)
            if target == "name":
                names.update(_split_names(value))
            elif target == "address":
                addresses.add(value.strip())
    return names, addresses


def fixture_mirror_identities(polaris_dir: Path) -> list[tuple[str, str]] | None:
    """Holder names and addresses from the seed data and the Polaris extracts.

    Returns None (an incomplete source, so questions stay local) when the extract folder
    is missing or unreadable, holds no extract, an extract holds no policy row, or a
    policy row lacks its name or address.
    """
    from app.legacy.polaris import parse_polaris_name
    from app.seed import POLICIES

    rows = [(policy[1], policy[2]) for policy in POLICIES]
    paths = sorted(polaris_dir.glob("*.psv")) if polaris_dir.is_dir() else []
    if not paths:
        return None
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            return None
        policy_rows = [line.split("|") for line in lines if line.startswith("P|")]
        if not policy_rows:
            return None
        for fields in policy_rows:
            if len(fields) < 4 or not fields[2].strip() or not fields[3].strip():
                return None
            try:
                name = parse_polaris_name(fields[2])
            except ValueError:
                name = fields[2].strip()
            rows.append((name, fields[3].strip()))
    return rows


def build_identities(
    catalog: PolicyCatalog, mirror_rows: Iterable[tuple[str, str]] | None
) -> KnownIdentities:
    names, addresses = catalog_identities(catalog)
    complete = mirror_rows is not None
    for name, address in mirror_rows or ():
        if name:
            names.update(_split_names(name))
        if address:
            addresses.add(address)
    return KnownIdentities(tuple(sorted(names)), tuple(sorted(addresses)), complete)


def default_boundary(catalog: PolicyCatalog, polaris_dir: Path | None = None) -> PrivacyBoundary:
    """The one boundary used by ingestion and by the app's search path.

    Both must build it from the same sources, or sanitized passage texts (and so their
    cache hashes) would differ between the ingestion run and search.
    """
    if polaris_dir is None:
        from app.config import FIXTURES_DIR

        polaris_dir = FIXTURES_DIR / "polaris"
    return PrivacyBoundary(build_identities(catalog, fixture_mirror_identities(polaris_dir)))


def _flex(words: list[str]) -> str:
    return r"\s+".join(re.escape(w) for w in words)


def _name_patterns(name: str) -> tuple[list[str], list[str]]:
    """(full-name variants, surname-alone variants) for one name."""
    words = [w for w in re.split(r"\s+", name.strip()) if w]
    if len(words) < 2:
        return ([re.escape(words[0])] if words else []), []
    first, last = words[0], words[-1]
    first_re, last_re, initial = re.escape(first), re.escape(last), re.escape(first[0])
    middle = r"(?:[A-Z]\.?\s*){1,3}"  # middle initials: "J.", "J", "J. K."
    full = [
        _flex(words),
        _flex([first, last]),
        rf"{first_re}\s+{middle}{last_re}",  # Riley J. North
        rf"{last_re}\s*,\s*{first_re}(?:\s+{middle})?",  # North, Riley (J.)
        # Initial forms are matched only when capitalised, so wording such as "a wood
        # fence" is never taken for "A. Wood".
        rf"(?-i:(?:{last_re}|{last_re.upper()})\s*,\s*{initial.upper()}\.?(?![\w]))",
        rf"(?-i:{initial.upper()}\.?\s*(?:[A-Z]\.?\s*){{0,2}}(?:{last_re}|{last_re.upper()}))",
        rf"{_TITLES}\s*{last_re}",
    ]
    return full, [re.escape(last)]


def _question_initial_patterns(name: str) -> list[str]:
    """Initial-plus-surname forms in any case, for questions only (F01).

    Covers "r.north", "r. north", "r north", "r.j. north" and "north, r." in any case.
    The initial must be followed by a dot or a space: a compact lowercase form such as
    "award" (a + ward) is an ordinary word, so "rnorth" stays a capitalised-only rule.
    Policy wording never goes through these rules.
    """
    words = [w for w in re.split(r"\s+", name.strip()) if w]
    if len(words) < 2:
        return []
    last, initial = re.escape(words[-1]), re.escape(words[0][0])
    gap = r"(?:\.\s*|\s+)"
    return [
        rf"{initial}{gap}(?:[a-z]{gap}){{0,2}}{last}",
        rf"{last}\s*,\s*{initial}(?:\.|(?![\w]))",
    ]


def _question_joined_patterns(name: str) -> list[str]:
    """A known first and last name together in any order the masking rules do not
    rewrite whole, in any case (P01, R01, C01).

    Used only to keep such a question local, never to rewrite it: the masking rules,
    and so the index version (T2 AC6), stay unchanged. Checked before masking, which
    could otherwise hide one word and leave the other (R01).

    The two forms the name rules mask whole stay masked, not refused: "first last" and
    "last, first". Every other pairing is refused:
    - first, then last, joined by any punctuation, a comma included ("june, okafor",
      "june-okafor"), with up to two middle initials ("june m., okafor");
    - last, then first, joined by spaces alone ("okafor june") or by any punctuation
      other than a lone comma ("okafor/june").
    """
    words = [w for w in re.split(r"\s+", name.strip()) if w]
    if len(words) < 2:
        return []
    first, last = re.escape(words[0]), re.escape(words[-1])
    initials = r"(?:\s+[a-z]\.?){0,2}"
    punct = r"(?:\s*(?:[^\w\s]|_)\s*){1,3}"
    punct_no_comma = r"(?:\s*(?:[^\w\s,]|_)\s*){1,3}"
    return [
        rf"{first}{initials}{punct}{last}",
        rf"{last}(?:\s+|{punct_no_comma}){first}",
    ]


def _address_patterns(address: str) -> list[str]:
    street = _street_part(address)
    words = street.split()
    number = words[0] if words and words[0][:1].isdigit() else ""
    rest = words[1:] if number else words
    if not rest:
        return [re.escape(street)] if street else []
    kind = rest[-1].lower().rstrip(".")
    name_words = rest[:-1] if kind in STREET_TYPES or kind in STREET_TYPES.values() else rest
    type_alt = ""
    if kind in STREET_TYPES:
        type_alt = rf"(?:{re.escape(kind)}|{re.escape(STREET_TYPES[kind])})\.?"
    elif kind in STREET_TYPES.values():
        long_forms = [k for k, v in STREET_TYPES.items() if v == kind]
        type_alt = rf"(?:{'|'.join(map(re.escape, [kind, *long_forms]))})\.?"
    patterns = []
    if name_words:
        named = _flex(name_words)
        typed = rf"{named}\s+{type_alt}" if type_alt else named
        prefix = rf"(?:{re.escape(number)}\s+)?" if number else ""
        patterns.append(prefix + typed)
        # A street name of two or more words is identifying even without its type.
        if len(name_words) >= 2 and type_alt:
            patterns.append(prefix + named)
    return patterns


class PrivacyBoundary:
    """The shared sanitization step in front of every external call."""

    def __init__(self, identities: KnownIdentities) -> None:
        self.identities = identities
        full: list[str] = []
        surnames: list[str] = []
        for name in identities.names:
            name_full, name_last = _name_patterns(name)
            full.extend(name_full)
            surnames.extend(name_last)
        addresses = [p for a in identities.addresses for p in _address_patterns(a)]
        self._name_re = _alternation(full, re.I)
        self._address_re = _alternation(addresses, re.I)
        # A surname alone is masked in questions only when written as a proper noun
        # (capitalised). These masking rules are unchanged (T2 AC6).
        self._surname_re = _alternation(
            [rf"(?:{s}|{s.upper()})" for s in surnames if s[:1].isupper()], 0
        )
        # A surname alone left after masking, in any case (lowercase, mixed case, a
        # family plural), keeps the question local: a refusal, not masking, so the
        # masking rules and the index version stay unchanged (T2 AC6, as P01, R01, C01).
        # No exceptions, not even for surnames that are also ordinary words ("north",
        # "bell", "juniper"): context rules proved unable to rule out a person reading
        # ("the north family", "the bike bell reported"), so privacy wins over recall.
        self._loose_surname_re = _alternation([rf"{s}(?:e?s)?" for s in surnames], re.I)
        # Initial-plus-surname in any case, questions only: a person may type "r. north".
        self._initial_re = _alternation(
            [p for name in identities.names for p in _question_initial_patterns(name)], re.I
        )
        self._joined_re = _alternation(
            [p for name in identities.names for p in _question_joined_patterns(name)], re.I
        )

    # Scrubbing ---------------------------------------------------------------

    def scrub(self, text: str, *, questions: bool = False) -> str:
        text = normalize_text(text)
        text = REFERENCE_RE.sub("[reference]", text)
        text = EMAIL_RE.sub("[email]", text)
        text = PHONE_RE.sub("[phone]", text)
        text = VEHICLE_RE.sub("[vehicle]", text)
        if self._address_re is not None:
            text = self._address_re.sub("[address]", text)
        if self._name_re is not None:
            text = self._name_re.sub("[name]", text)
        if questions:
            # Shape-based rules only for free text typed by a person; policy wording
            # ("60 days in a row") would otherwise lose words.
            text = LOCAL_PHONE_RE.sub("[phone]", text)
            text = STREET_RE.sub("[address]", text)
            if self._initial_re is not None:
                text = self._initial_re.sub("[name]", text)
            if self._surname_re is not None:
                text = self._surname_re.sub("[name]", text)
        return text

    def findings(self, text: str, *, questions: bool = False) -> list[str]:
        """Categories of anything identifying in the text (never the values)."""
        probe = _PLACEHOLDER_RE.sub(" ", normalize_text(text))
        found = []
        checks = [
            ("reference", REFERENCE_RE),
            ("email", EMAIL_RE),
            ("phone", PHONE_RE),
            ("vehicle", VEHICLE_RE),
            ("address", self._address_re),
            ("name", self._name_re),
            ("residual", _RESIDUAL_RE),
        ]
        if questions:
            if _QUESTION_FRAGMENT_RE.search(normalize_text(text)):
                found.append("residual")
            checks += [
                ("residual", _QUESTION_DIGITS_RE),
                ("name", self._joined_re),
                ("phone", LOCAL_PHONE_RE),
                ("address", STREET_RE),
                ("name", self._initial_re),
                ("name", self._surname_re),
                ("name", self._loose_surname_re),
            ]
        for category, pattern in checks:
            if pattern is not None and pattern.search(probe) and category not in found:
                found.append(category)
        return found

    def is_clean(self, text: str) -> bool:
        """The adapter's last check before any outgoing call (document rules)."""
        return isinstance(text, str) and not self.findings(text)

    def is_clean_question(self, text: str) -> bool:
        """The adapter's last check for a question (adds the shape-based rules)."""
        return isinstance(text, str) and not self.findings(text, questions=True)

    # Documents ---------------------------------------------------------------

    @staticmethod
    def passage_allowed(passage: Passage) -> bool:
        if passage.kind in EMBEDDED_KINDS:
            return True
        fields = EMBEDDED_FIELDS.get(passage.kind)
        if not fields or ": " not in passage.body:
            return False
        label = passage.body.split(": ", 1)[0]
        return label in fields and label not in NEVER_SENT_FIELDS

    @staticmethod
    def identity_row(passage: Passage) -> bool:
        """A declarations row that only names the holder, the policy or the vehicle."""
        return (
            passage.kind == DECLARATIONS_ITEM
            and passage.body.split(": ", 1)[0] in IDENTITY_ROW_FIELDS
        )

    def passage_input(self, passage: Passage) -> OutboundText:
        if not self.passage_allowed(passage):
            return OutboundText(None, "local_only_field")
        text = self.scrub(passage.retrieval_text)
        if self.findings(text):
            return OutboundText(None, "residual_match")
        return OutboundText(text)

    # Questions ---------------------------------------------------------------

    def keyword_query(self, question: str) -> str:
        """The question for local keyword search, with identifying values removed (F05).

        Never sent anywhere; the same scrub as an outgoing question, with the
        placeholders dropped so "[name]" cannot match the word "name" in a passage.
        """
        if not isinstance(question, str):
            return ""
        text = self.scrub(" ".join(question[:MAX_RAW_QUESTION_CHARS].split()), questions=True)
        return " ".join(_PLACEHOLDER_RE.sub(" ", text).split())

    def question_input(self, question: str) -> OutboundText:
        if not isinstance(question, str):
            return OutboundText(None, "invalid")
        if not self.identities.complete:
            return OutboundText(None, "identities_unavailable")
        if len(question) > MAX_RAW_QUESTION_CHARS:
            return OutboundText(None, "too_long")
        # A joined name is checked before masking: masking "JUNE|OKAFOR" would hide the
        # surname and leave the first name, which is no longer recognisable (R01).
        if self._joined_re is not None and self._joined_re.search(normalize_text(question)):
            return OutboundText(None, "residual_match")
        # Scrub the whole question first, so the length limit can never cut a name or
        # address in half and leave a fragment the patterns no longer recognise.
        text = self.scrub(" ".join(question.split()), questions=True)
        text = _limit(text, MAX_QUESTION_CHARS)
        text = self.scrub(text, questions=True)
        if self.findings(text, questions=True):
            return OutboundText(None, "residual_match")
        if not re.search(r"[A-Za-z]{2,}", _PLACEHOLDER_RE.sub(" ", text)):
            return OutboundText(None, "empty_after_scrub")
        return OutboundText(text)


def _alternation(patterns: list[str], flags: int) -> re.Pattern[str] | None:
    unique = sorted(set(p for p in patterns if p), key=len, reverse=True)
    if not unique:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(unique) + r")(?![\w])", flags)


def _limit(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip()


# Logs ------------------------------------------------------------------------

_LOG_CONTEXT = b"juniper-vale/policy-search-log/v1"
LOG_KEY_ENV = "LOSS_DESK_POLICY_LOG_KEY"


class ClaimPseudonymizer:
    """Keyed hash (HMAC-SHA256, truncated) of a claim number for policy logs (T3 AC10).

    The key comes from LOSS_DESK_POLICY_LOG_KEY. When it is unset, a random key is made
    at start-up, so identifiers match only within one run. The key is never logged.
    """

    def __init__(self, key: str = "") -> None:
        if key:
            self._key = hmac.new(key.encode(), _LOG_CONTEXT, hashlib.sha256).digest()
        else:
            self._key = secrets.token_bytes(32)

    def __repr__(self) -> str:
        return "ClaimPseudonymizer(key=<hidden>)"

    def __call__(self, claim_number: str) -> str:
        digest = hmac.new(self._key, claim_number.encode(), hashlib.sha256).hexdigest()
        return f"claim-{digest[:16]}"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ClaimPseudonymizer:
        """Read the key from LOSS_DESK_POLICY_LOG_KEY.

        It is read here, not kept in Settings, so the key never sits in an object that
        is passed around or printed.
        """
        source = os.environ if environ is None else environ
        return cls(source.get(LOG_KEY_ENV, "").strip())
