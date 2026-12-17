"""Policy document catalog, structural passages and the effective-document resolver (T1).

The documents are plain Markdown copies from the document store, one policy term
per file. This module loads every file in the configured folder, splits each
document into clause-level passages with stable ids, links declarations lines to
the provisions that modify them, and resolves which document applies to a policy
on a date of loss. It never guesses: a date that the documents cannot settle
returns "No policy document found" or "Ambiguous version, manual review".

No model call and no network access happen here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

NO_DOCUMENT_MESSAGE = "No policy document found for this policy and date of loss"
AMBIGUOUS_MESSAGE = "Ambiguous version, manual review"

MAX_PASSAGE_CHARS = 800
# Bump when passage boundaries, ids or retrieval_text change. Part of the T2 vector
# cache's index version, so stored vectors are never reused for different passages.
CHUNKING_VERSION = "chunks-1"

DOC_ID_PATTERN = re.compile(r"^JVM-DOC-[A-Z]{2}-\d{5}-\d{4}(?:-A\d+)?$")
PASSAGE_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
POLICY_NUMBER_PATTERN = re.compile(r"^JVM-[A-Z]{2}-\d{5}$")
# A dollar amount, or a percentage of a financial base ("10% of the Coverage A limit").
# Other percentages ("100% wool", "a 5% chance") are not amounts.
AMOUNT_PATTERN = re.compile(
    r"\$\d[\d,]*"
    r"|\b\d+(?:\.\d+)?% of (?:the |each |your )?(?:[A-Za-z]+ ){0,4}?"
    r"(?:limit|deductible|premium|loss|value|amount)s?\b"
)

_DOC_ID_PARTS = re.compile(
    r"^JVM-DOC-(?P<line>[A-Z]{2})-(?P<number>\d{5})-\d{4}(?P<amendment>-A\d+)?$"
)
# Headings the parser depends on, matched without regard to letter case.
_KNOWN_HEADINGS = {
    h.lower(): h
    for h in (
        "Declarations",
        "Policy wording",
        "Coverages and limits",
        "Deductibles",
        "Forms and endorsements",
        "Endorsements attached",
    )
}
_REQUIRED_SECTIONS = ("Declarations", "Coverages and limits", "Policy wording")

_HEADER_FIELD = re.compile(r"^- \*\*(?P<label>[^*]+):\*\* (?P<value>.+)$")
_TABLE_ROW = re.compile(r"^\|(?P<cells>.+)\|\s*$")
_BULLET = re.compile(r"^(?P<indent>\s*)- (?P<text>.+)$")
_NUMBERED = re.compile(r"^(?P<number>\d+)\. (?P<text>.+)$")
_BOLD_LABEL = re.compile(r"^\*\*(?P<label>[^*]+?):?\*\*:? ?(?P<rest>.*)$")
# Whole date tokens only: "10/28/20260" is not read as 10/28/2026.
_PERIOD = re.compile(
    r"(?<![\d/])(?P<start>\d{2}/\d{2}/\d{4}) to (?P<end>\d{2}/\d{2}/\d{4})(?![\d/])"
)
_EFFECTIVE = re.compile(r"effective (?P<date>\d{2}/\d{2}/\d{4})(?![\d/])")
# State amendatory forms ("JV-HO OR AM") are attached as a wording section named after
# the form; every other declared form needs an attached provision.
_STATE_AMENDATORY = re.compile(r"^JV-[A-Z]{2} [A-Z]{2} AM$")
_FORM_CODE = re.compile(
    r"^(?P<code>JV-[A-Z]{2}(?: [A-Z]{2})? [A-Z0-9]+) \((?P<edition>\d{2}/\d{2})\)"
)
# Declarations rows that must appear once: a second value would silently win.
_SINGLE_DECLARATIONS = {"Policy number", "Policy period", "Policy form"}
_SECTION_PREFIX = re.compile(r"^(?:Section [IVX]+|Part [A-Z]):\s*")
_PART_LETTER = re.compile(r"^Part (?P<letter>[A-Z]):")
_COVERAGE_LETTER = re.compile(r"^(?P<letter>[A-Z])\. ")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"])")
_EXCLUSION_START = re.compile(r"^We do not\b")
_DEFINITION_START = re.compile(r"^[A-Z][A-Za-z -]{0,40}\bmeans\b")
_COVERAGE_START = re.compile(r"^Coverages? [A-Z]\b")
# "Coverage C", "Coverages A and B", "Coverages A, B and C". The trailing \b stops
# "Coverage A, Dwelling" from reading as A and D.
_COVERAGE_MENTION = re.compile(r"\bCoverages? (?P<letters>[A-Z](?:(?:, | and | or )[A-Z])*)\b")
_SECTION_II = re.compile(r"\bSection II\b")

# Passage kinds. T2 uses them for its outbound allow-list.
DECLARATIONS_ITEM = "declarations_item"
COVERAGE_LINE = "coverage_line"
DEDUCTIBLE_LINE = "deductible_line"
FORM = "form"
FORM_DETAIL = "form_detail"
PREMIUM = "premium"
WORDING = "wording"
DEFINITION = "definition"
EXCLUSION = "exclusion"
CONDITION = "condition"
ENDORSEMENT = "endorsement"


class PolicyDocumentError(ValueError):
    """A document is missing a field the catalog needs."""


@dataclass(frozen=True, slots=True)
class Passage:
    doc_id: str
    passage_id: str
    kind: str
    heading_path: tuple[str, ...]
    source_text: str
    retrieval_text: str
    line_start: int
    line_end: int
    lead_in: str = ""
    related: tuple[str, ...] = ()
    # Source lines of the shared lead-in (0 when there is none). The lead-in sits above
    # the list, outside line_start..line_end, so a citation needs both ranges.
    lead_in_line_start: int = 0
    lead_in_line_end: int = 0
    # The structural unit this passage came from: its own id, or for the numbered parts
    # of a unit split at the 800-character limit, the unsplit id ("exclusions-1").
    unit_id: str = ""

    @property
    def body(self) -> str:
        """The passage text without its shared lead-in."""
        return self.source_text.removeprefix(self.lead_in).lstrip("\n")

    @property
    def has_amount(self) -> bool:
        return bool(AMOUNT_PATTERN.search(self.source_text))


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    doc_id: str
    title: str
    document_type: str
    issued: date | None
    policy_number: str
    period_start: date
    period_end: date
    effective_date: date | None
    replaces: str | None
    reason: str
    form_codes: tuple[str, ...]
    passages: tuple[Passage, ...]
    source_name: str

    def passage(self, passage_id: str) -> Passage | None:
        return next((p for p in self.passages if p.passage_id == passage_id), None)


@dataclass(frozen=True, slots=True)
class CatalogFlag:
    code: str
    doc_ids: tuple[str, ...]
    message: str


@dataclass(frozen=True, slots=True)
class Resolved:
    document: PolicyDocument
    reason: str
    boundary: bool = False


@dataclass(frozen=True, slots=True)
class NoDocument:
    policy_number: str
    date_of_loss: date
    message: str = NO_DOCUMENT_MESSAGE


@dataclass(frozen=True, slots=True)
class Ambiguous:
    policy_number: str
    date_of_loss: date
    candidates: tuple[str, ...]
    reason: str
    message: str = AMBIGUOUS_MESSAGE


Resolution = Resolved | NoDocument | Ambiguous


@dataclass(frozen=True, slots=True)
class _Term:
    start: date
    end: date
    documents: tuple[PolicyDocument, ...]


@dataclass
class PolicyCatalog:
    documents: dict[str, PolicyDocument] = field(default_factory=dict)
    flags: list[CatalogFlag] = field(default_factory=list)
    # Policies with a document that failed validation: never resolved by guessing.
    invalid_policies: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, folder: Path) -> PolicyCatalog:
        catalog = cls()
        if not folder.is_dir():
            return catalog
        root = folder.resolve()
        for path in sorted(folder.rglob("*.md")):
            if path.name.lower() == "readme.md":
                continue
            # Only regular files inside the approved folder are read (AC10).
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                catalog._reject(path, "outside_folder", "is a link or lies outside the folder")
                continue
            catalog._add(path)
        catalog._check_versions()
        return catalog

    def _reject(self, path: Path, code: str, problem: str, text: str = "") -> None:
        """Flag a file that cannot be catalogued and block every policy it names.

        The flag quotes only a well-formed document id and a fixed message, never the
        file's own text, because the flags are printed in the missing-documents report.
        """
        doc_id = path.stem if DOC_ID_PATTERN.match(path.stem) else ""
        label = doc_id or "A file with a non-standard name"
        self.flags.append(CatalogFlag(code, (doc_id,) if doc_id else (), f"{label}: {problem}"))
        # Fail closed for the policy in the file name and every policy number row in the
        # declarations, whatever their order, so a conflicting identity resolves none.
        for policy in sorted({policy_number_for(doc_id), *_policy_number_hints(text)}):
            if POLICY_NUMBER_PATTERN.match(policy):
                self.invalid_policies.setdefault(policy, []).append(doc_id or "unnamed file")

    def _add(self, path: Path) -> None:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            self._reject(path, "invalid_document", "the file cannot be read as UTF-8 text")
            return
        try:
            document = parse_document(text, source_name=path.name)
        except PolicyDocumentError as exc:
            self._reject(path, "invalid_document", str(exc), text)
            return
        if document.doc_id in self.documents:
            self.flags.append(
                CatalogFlag(
                    "duplicate_document_id",
                    (document.doc_id,),
                    f"{document.doc_id} appears in more than one file",
                )
            )
            self.invalid_policies.setdefault(document.policy_number, []).append(document.doc_id)
            return
        self.documents[document.doc_id] = document

    def _check_versions(self) -> None:
        for policy_number, terms in self._terms_by_policy().items():
            for index, term in enumerate(terms):
                for other in terms[index + 1 :]:
                    if term.start <= other.end and other.start <= term.end:
                        self.flags.append(
                            CatalogFlag(
                                "overlapping_terms",
                                tuple(d.doc_id for d in (*term.documents, *other.documents)),
                                f"{policy_number}: terms {term.start} to {term.end} and "
                                f"{other.start} to {other.end} overlap",
                            )
                        )
                by_date: dict[date, list[str]] = {}
                for document in term.documents:
                    if document.replaces and document.replaces not in self.documents:
                        self.flags.append(
                            CatalogFlag(
                                "missing_replaces_target",
                                (document.doc_id,),
                                f"{document.doc_id} replaces {document.replaces}, which is not "
                                "in the catalog",
                            )
                        )
                    if document.replaces and document.effective_date is None:
                        self.flags.append(
                            CatalogFlag(
                                "missing_effective_date",
                                (document.doc_id,),
                                f"{document.doc_id} is an amended version with no effective date",
                            )
                        )
                    problem = self._chain_problem(document)
                    if problem:
                        target = document.replaces or ""
                        self.flags.append(
                            CatalogFlag(
                                "invalid_version_chain",
                                tuple(
                                    dict.fromkeys(
                                        d for d in (document.doc_id, target) if d in self.documents
                                    )
                                ),
                                f"{document.doc_id} {problem}",
                            )
                        )
                    if document.effective_date is not None:
                        by_date.setdefault(document.effective_date, []).append(document.doc_id)
                for effective, doc_ids in by_date.items():
                    if len(doc_ids) > 1:
                        self.flags.append(
                            CatalogFlag(
                                "same_effective_date",
                                tuple(sorted(doc_ids)),
                                f"{policy_number}: {len(doc_ids)} versions take effect on "
                                f"{effective}",
                            )
                        )

    def _chain_problem(self, document: PolicyDocument) -> str:
        """Why an amended version's "replaces" link is not a valid predecessor, or ""."""
        if not document.replaces:
            return ""
        if document.replaces == document.doc_id:
            return "replaces itself"
        target = self.documents.get(document.replaces)
        if target is None:
            return ""  # reported as missing_replaces_target
        if (target.policy_number, target.period_start, target.period_end) != (
            document.policy_number,
            document.period_start,
            document.period_end,
        ):
            return f"replaces {target.doc_id}, which is not in the same policy term"
        seen = {document.doc_id}
        current: PolicyDocument | None = target
        while current is not None and current.replaces:
            if current.doc_id in seen:
                return "is part of a circular replaces chain"
            seen.add(current.doc_id)
            current = self.documents.get(current.replaces)
        if document.effective_date is not None:
            if not document.period_start <= document.effective_date <= document.period_end:
                return "takes effect outside its policy term"
            if (
                target.effective_date is not None
                and target.effective_date >= document.effective_date
            ):
                return f"takes effect on or before {target.doc_id}, which it replaces"
        return ""

    def _terms_by_policy(self) -> dict[str, list[_Term]]:
        grouped: dict[str, dict[tuple[date, date], list[PolicyDocument]]] = {}
        for document in self.documents.values():
            key = (document.period_start, document.period_end)
            grouped.setdefault(document.policy_number, {}).setdefault(key, []).append(document)
        return {
            policy: [
                _Term(start, end, tuple(sorted(docs, key=lambda d: d.doc_id)))
                for (start, end), docs in sorted(terms.items())
            ]
            for policy, terms in grouped.items()
        }

    def policies(self) -> list[str]:
        return sorted({d.policy_number for d in self.documents.values()})

    def documents_for(self, policy_number: str) -> list[PolicyDocument]:
        return sorted(
            (d for d in self.documents.values() if d.policy_number == policy_number),
            key=lambda d: d.doc_id,
        )

    def broken_documents(self) -> set[str]:
        codes = {"missing_replaces_target", "missing_effective_date", "invalid_version_chain"}
        return {doc_id for flag in self.flags if flag.code in codes for doc_id in flag.doc_ids}

    def resolve(self, policy_number: str, date_of_loss: date) -> Resolution:
        """Pick the document in force on the date of loss, or say why none can be picked."""
        if policy_number in self.invalid_policies:
            return Ambiguous(
                policy_number,
                date_of_loss,
                tuple(sorted(self.invalid_policies[policy_number])),
                "A document for this policy failed validation, so no version can be chosen.",
            )
        terms = self._terms_by_policy().get(policy_number, [])
        covering = [t for t in terms if t.start <= date_of_loss <= t.end]
        if not covering:
            return NoDocument(policy_number, date_of_loss)
        if len(covering) > 1:
            return Ambiguous(
                policy_number,
                date_of_loss,
                tuple(d.doc_id for t in covering for d in t.documents),
                "More than one policy term covers the date of loss.",
            )
        term = covering[0]
        broken = self.broken_documents()
        if any(d.doc_id in broken for d in term.documents):
            return Ambiguous(
                policy_number,
                date_of_loss,
                tuple(d.doc_id for d in term.documents),
                "The version chain for this term is incomplete or inconsistent (a replaced "
                "document or an effective date is missing, or a replaces link is invalid).",
            )
        eligible = [
            d
            for d in term.documents
            if d.effective_date is not None and d.effective_date <= date_of_loss
        ]
        if not eligible:
            return NoDocument(policy_number, date_of_loss)
        latest_date = max(d.effective_date for d in eligible if d.effective_date)
        latest = [d for d in eligible if d.effective_date == latest_date]
        earlier = [d for d in eligible if d.effective_date and d.effective_date < latest_date]
        previous: list[str] = []
        if date_of_loss == latest_date and earlier:
            # On a version's effective date the version before it may still apply (12:01 a.m.).
            previous_date = max(d.effective_date for d in earlier if d.effective_date)
            previous = [d.doc_id for d in earlier if d.effective_date == previous_date]
        if len(latest) > 1:
            return Ambiguous(
                policy_number,
                date_of_loss,
                (*previous, *(d.doc_id for d in latest)),
                f"{len(latest)} versions take effect on the same date, {_fmt(latest_date)}.",
            )
        chosen = latest[0]
        if previous:
            return Ambiguous(
                policy_number,
                date_of_loss,
                (*previous, chosen.doc_id),
                f"{chosen.doc_id} takes effect at 12:01 a.m. on the date of loss, and the claim "
                "records only a date, so the date alone cannot show which version applied.",
            )
        later = sorted(
            (d for d in term.documents if d.effective_date and d.effective_date > date_of_loss),
            key=lambda d: d.effective_date or date.max,
        )
        boundary = date_of_loss in (term.start, term.end)
        reason = (
            f"Policy term {_fmt(term.start)} to {_fmt(term.end)}. {chosen.doc_id}, effective "
            f"{_fmt(latest_date)}, is the latest version in force on the date of loss "
            f"{_fmt(date_of_loss)}."
        )
        for document in later:
            reason += (
                f" {document.doc_id}, effective {_fmt(document.effective_date)}, does not "
                "apply yet."
            )
        if boundary:
            edge = "first" if date_of_loss == term.start else "last"
            reason += f" Boundary: the date of loss is the {edge} day of the term."
        return Resolved(chosen, reason, boundary)


def passages_for(resolution: Resolution) -> tuple[Passage, ...]:
    """The only way to get passages for search: from a resolved document."""
    if not isinstance(resolution, Resolved):
        raise TypeError("Passages are available only for a resolved policy document.")
    return resolution.document.passages


def _fmt(value: date | None) -> str:
    return value.strftime("%m/%d/%Y") if value else "unknown"


def _parse_date(value: str) -> date:
    try:
        return datetime.strptime(value, "%m/%d/%Y").date()
    except ValueError:
        # strptime's message quotes the input; keep flag messages free of document text.
        raise PolicyDocumentError("a date is not a valid calendar date") from None


def _policy_number_hints(text: str) -> list[str]:
    """Every policy number row in an unparsed document; the caller checks the pattern."""
    return re.findall(r"^\| Policy number \| (\S+) \|", text, re.M)


def _plain(text: str) -> str:
    """Markdown inline bold removed; the document's words are otherwise unchanged."""
    match = _BOLD_LABEL.match(text)
    if match:
        rest = match.group("rest").strip()
        return f"{match.group('label')}: {rest}" if rest else f"{match.group('label')}:"
    return text.replace("**", "")


def _slug(heading: str) -> str:
    text = _SECTION_PREFIX.sub("", heading).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_END.split(text) if s]


def _clause_groups(paragraph: str) -> list[str]:
    """Split a paragraph only where it joins different clauses.

    An exclusion sentence ("We do not ...") or a definition sentence ("Collision
    means ...") is its own passage, and the sentence after one starts a new
    passage. A sentence that starts a provision for other coverages ("Coverage C
    insures ...") starts a new passage. Other paragraphs stay whole.
    """
    groups: list[list[str]] = []
    previous_special = False
    for sentence in _sentences(paragraph):
        special = bool(_EXCLUSION_START.match(sentence) or _DEFINITION_START.match(sentence))
        if not groups or special or previous_special or _COVERAGE_START.match(sentence):
            groups.append([sentence])
        else:
            groups[-1].append(sentence)
        previous_special = special
    return [" ".join(group) for group in groups]


def _kind_for_sentence(text: str, default: str) -> str:
    if _EXCLUSION_START.match(text):
        return EXCLUSION
    if _DEFINITION_START.match(text):
        return DEFINITION
    return default


def _wording_kind(heading: str) -> str:
    lowered = heading.lower()
    if "exclusion" in lowered:
        return EXCLUSION
    if "condition" in lowered:
        return CONDITION
    if "endorsement" in lowered:
        return ENDORSEMENT
    return WORDING


@dataclass
class _Unit:
    section: str
    kind: str
    heading_path: tuple[str, ...]
    body: str
    line_start: int
    line_end: int
    lead_in: str = ""
    lead_in_lines: tuple[int, int] = (0, 0)


def policy_number_for(doc_id: str) -> str:
    """The policy a well-formed document id belongs to, for example JVM-HO-20481."""
    parts = _DOC_ID_PARTS.match(doc_id)
    return f"JVM-{parts['line']}-{parts['number']}" if parts else ""


def parse_document(text: str, *, source_name: str = "") -> PolicyDocument:
    """Parse one document. Raises PolicyDocumentError, with a fixed message, if it is invalid.

    Messages never quote the document's own text, so they are safe in the report.
    """
    lines = text.splitlines()
    title = next((line[2:].strip() for line in lines if line.startswith("# ")), "")
    header: dict[str, str] = {}
    for line in lines:
        if line.startswith("## "):
            break
        match = _HEADER_FIELD.match(line)
        if match:
            if match.group("label") in header:
                raise PolicyDocumentError("a header field appears more than once")
            header[match.group("label")] = match.group("value").strip()

    doc_id = header.get("Document", "")
    if not DOC_ID_PATTERN.match(doc_id):
        raise PolicyDocumentError("missing or malformed document id")
    if source_name and Path(source_name).stem != doc_id:
        raise PolicyDocumentError("file name does not match the document id")
    if not title:
        raise PolicyDocumentError("missing title")
    if not header.get("Document type"):
        raise PolicyDocumentError("missing document type")
    issued_raw = header.get("Declarations issued", "")
    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", issued_raw):
        raise PolicyDocumentError("missing or malformed declarations issued date")
    replaces = header.get("Replaces") or None
    if replaces and not DOC_ID_PATTERN.match(replaces):
        raise PolicyDocumentError("malformed replaces document id")
    # An amended version is marked four ways and all four must agree (t1 R1): an id
    # ending -A<n>, an "Amended ..." document type, a Replaces field and a reason.
    reason = header.get("Reason for this version", "")
    amendment_marks = (
        bool(_DOC_ID_PARTS.match(doc_id)["amendment"]),
        header["Document type"].lower().startswith("amended "),
        bool(replaces),
        bool(reason),
    )
    if len(set(amendment_marks)) != 1:
        raise PolicyDocumentError(
            "amended version metadata disagrees: an id ending -A<n>, an amended document "
            "type, a replaces field and a reason for this version must appear together"
        )
    if len(_EFFECTIVE.findall(reason)) > 1:
        raise PolicyDocumentError("the reason for this version names more than one effective date")

    units = _units(lines)
    _check_units(lines, units)
    # Identity-bearing rows must appear once; a second value would silently win (t1 R2).
    declarations: dict[str, str] = {}
    for unit in units:
        if unit.kind == DECLARATIONS_ITEM and ": " in unit.body:
            label, value = unit.body.split(": ", 1)
            if label in _SINGLE_DECLARATIONS and label in declarations:
                raise PolicyDocumentError(
                    f"the declarations list the {label.lower()} more than once"
                )
            declarations.setdefault(label, value)
    policy_number = declarations.get("Policy number", "")
    if not policy_number:
        raise PolicyDocumentError("missing policy number")
    # Identity contract: the policy in the document id and in the declarations agree.
    if policy_number != policy_number_for(doc_id):
        raise PolicyDocumentError("declarations policy number does not match the document id")
    periods = _PERIOD.findall(declarations.get("Policy period", ""))
    if len(periods) > 1:
        raise PolicyDocumentError("the policy period names more than one date range")
    period = _PERIOD.search(declarations.get("Policy period", ""))
    if not period:
        raise PolicyDocumentError("missing or malformed policy period")
    period_start = _parse_date(period.group("start"))
    period_end = _parse_date(period.group("end"))
    if period_end < period_start:
        raise PolicyDocumentError("policy period ends before it starts")

    effective_date: date | None
    if replaces:
        found = _EFFECTIVE.search(reason)
        effective_date = _parse_date(found.group("date")) if found else None
    else:
        effective_date = period_start
    issued = _parse_date(issued_raw)

    passages = _passages(doc_id, units)
    form_codes = _check_forms(passages, declarations.get("Policy form", ""))
    return PolicyDocument(
        doc_id=doc_id,
        title=title,
        document_type=header.get("Document type", ""),
        issued=issued,
        policy_number=policy_number,
        period_start=period_start,
        period_end=period_end,
        effective_date=effective_date,
        replaces=replaces,
        reason=reason,
        form_codes=tuple(form_codes),
        passages=_link(passages),
        source_name=source_name,
    )


def _units(lines: list[str]) -> list[_Unit]:
    """Structural units in document order: one per table row, list item or clause."""
    units: list[_Unit] = []
    h2 = h3 = ""
    paragraph: list[str] = []
    paragraph_start = 0
    lead_in = ""
    lead_in_lines = (0, 0)

    def path() -> tuple[str, ...]:
        return tuple(h for h in (h2, h3) if h)

    def section() -> str:
        if h2 == "Declarations":
            return {
                "": "declarations",
                "Coverages and limits": "coverages",
                "Deductibles": "deductibles",
                "Forms and endorsements": "forms",
            }.get(h3, _slug(h3))
        return _slug(h3 or h2)

    def flush_paragraph(end: int) -> None:
        nonlocal paragraph, lead_in, lead_in_lines
        if not paragraph:
            return
        text = " ".join(part.strip() for part in paragraph)
        paragraph = []
        if h2 != "Policy wording" or not h3:
            return
        if text.endswith(":"):
            lead_in = text
            lead_in_lines = (paragraph_start, end)
            return
        lead_in = ""
        lead_in_lines = (0, 0)
        default = _wording_kind(h3)
        for group in _clause_groups(text):
            units.append(
                _Unit(
                    section(),
                    _kind_for_sentence(group, default),
                    path(),
                    group,
                    paragraph_start,
                    end,
                )
            )

    for number, raw in enumerate(lines, start=1):
        line = raw.rstrip()
        if line.startswith("## ") or line.startswith("### "):
            flush_paragraph(number - 1)
            lead_in = ""
            lead_in_lines = (0, 0)
            heading = line.split(" ", 1)[1].strip()
            heading = _KNOWN_HEADINGS.get(heading.lower(), heading)
            if line.startswith("## "):
                h2, h3 = heading, ""
            else:
                h3 = heading
            continue
        if not h2 or line.startswith(">"):
            continue
        if not line.strip():
            flush_paragraph(number - 1)
            continue
        table = _TABLE_ROW.match(line)
        if table:
            flush_paragraph(number - 1)
            cells = [c.strip() for c in table.group("cells").split("|")]
            if len(cells) != 2 or set(cells[0]) <= {"-", " "} or cells[0] in {"Item", "Coverage"}:
                continue
            kind = DECLARATIONS_ITEM
            if h3 == "Coverages and limits":
                kind = DEDUCTIBLE_LINE if "deductible" in cells[0].lower() else COVERAGE_LINE
            units.append(_Unit(section(), kind, path(), f"{cells[0]}: {cells[1]}", number, number))
            continue
        bullet = _BULLET.match(line)
        numbered = _NUMBERED.match(line)
        if bullet or numbered:
            flush_paragraph(number - 1)
            if bullet and bullet.group("indent"):
                units.append(
                    _Unit(
                        "form-details",
                        FORM_DETAIL,
                        path(),
                        _plain(bullet.group("text")),
                        number,
                        number,
                    )
                )
                continue
            body = _plain(bullet.group("text")) if bullet else line
            if h2 == "Declarations":
                kind = DEDUCTIBLE_LINE if h3 == "Deductibles" else FORM
                units.append(_Unit(section(), kind, path(), body, number, number))
                continue
            if h2 == "Policy wording" and h3:
                if _wording_kind(h3) == EXCLUSION and not lead_in:
                    # A listed exclusion without its lead-in would lose the negation.
                    raise PolicyDocumentError(
                        f"the exclusion list item at line {number} has no lead-in"
                    )
                units.append(
                    _Unit(
                        section(),
                        _wording_kind(h3),
                        path(),
                        body,
                        number,
                        number,
                        lead_in,
                        lead_in_lines if lead_in else (0, 0),
                    )
                )
            continue
        if line.startswith("**") and h2 == "Declarations":
            flush_paragraph(number - 1)
            units.append(_Unit("premium", PREMIUM, path(), _plain(line), number, number))
            continue
        if not paragraph:
            paragraph_start = number
            # A new paragraph ends the previous list's lead-in.
            lead_in = ""
            lead_in_lines = (0, 0)
        paragraph.append(line)
    flush_paragraph(len(lines))
    return units


def _form_key(text: str) -> tuple[str, str] | None:
    """(code, edition) of a form reference, for example ("JV-HO 54", "01/24")."""
    found = _FORM_CODE.match(text)
    return (found.group("code"), found.group("edition")) if found else None


def _check_forms(passages: list[Passage], policy_form: str) -> list[str]:
    """Declared forms and attached endorsements must agree on code and edition.

    The policy form (the base form, from the "Policy form" declarations row) needs no
    attached provision. A state amendatory form is attached as a wording section named
    after it. Every other declared form needs an attached provision with the same code
    and edition, and every attached provision needs a declared form.
    """
    declared: dict[tuple[str, str], Passage] = {}
    for passage in passages:
        if passage.kind == FORM:
            key = _form_key(passage.body)
            if key is None:
                raise PolicyDocumentError(
                    f"unrecognised form or endorsement code at line {passage.line_start}"
                )
            declared[key] = passage
    base = _form_key(policy_form)
    if base is None or base not in declared:
        raise PolicyDocumentError("the policy form is missing or not declared with its edition")
    attached: set[tuple[str, str]] = set()
    checked_units: set[str] = set()
    for passage in passages:
        if passage.heading_path[-1:] == ("Endorsements attached",):
            # Only the first part of a split endorsement carries its code and edition;
            # the numbered parts after it continue the same provision.
            if passage.unit_id in checked_units:
                continue
            checked_units.add(passage.unit_id)
            key = _form_key(passage.body)
            if key is None or key not in declared:
                raise PolicyDocumentError(
                    f"attached endorsement at line {passage.line_start} is not declared "
                    "with the same code and edition"
                )
            attached.add(key)
    sections = {
        _norm(p.heading_path[-1]) for p in passages if p.heading_path[:1] == ("Policy wording",)
    }
    for key, passage in declared.items():
        title = _norm(re.sub(r"^.*?\(\d{2}/\d{2}\) ", "", passage.body))
        amendatory = bool(_STATE_AMENDATORY.match(key[0])) and title in sections
        if key != base and key not in attached and not amendatory:
            raise PolicyDocumentError(
                f"declared form at line {passage.line_start} has no attached provision "
                "with the same code and edition"
            )
    return [code for code, _ in declared]


def _check_units(lines: list[str], units: list[_Unit]) -> None:
    """Fail closed when the parser would lose content: every content line must be used.

    A heading the parser does not support, a table of another shape or text outside the
    known sections would otherwise drop out of the catalog without anyone noticing.
    """
    headings = {
        _KNOWN_HEADINGS.get(line.split(" ", 1)[1].strip().lower(), "")
        for line in lines
        if line.startswith(("## ", "### "))
    }
    for section in _REQUIRED_SECTIONS:
        if section not in headings:
            raise PolicyDocumentError(f"missing required section: {section}")
    used: set[int] = set()
    for unit in units:
        used.update(range(unit.line_start, unit.line_end + 1))
        if unit.lead_in:
            used.update(range(unit.lead_in_lines[0], unit.lead_in_lines[1] + 1))
    first_section = next(
        (i for i, line in enumerate(lines, start=1) if line.startswith("## ")), len(lines)
    )
    for number, raw in enumerate(lines[first_section:], start=first_section + 1):
        line = raw.strip()
        # Blockquotes are skipped only above the first section (the document's notice);
        # inside a section one is unplaced content and rejects the document.
        if not line or line.startswith("#") or number in used:
            continue
        table = _TABLE_ROW.match(line)
        if table:
            cells = [c.strip() for c in table.group("cells").split("|")]
            if set("".join(cells)) <= {"-", " "} or cells[0] in {"Item", "Coverage"}:
                continue
        raise PolicyDocumentError(f"unsupported structure at line {number}")


def _split_long(body: str, lead_in: str) -> list[str]:
    """Split a unit over the limit at sentence boundaries; the lead-in repeats in each part."""
    prefix = len(lead_in) + 1 if lead_in else 0
    if prefix + len(body) <= MAX_PASSAGE_CHARS:
        return [body]
    parts: list[str] = []
    current = ""
    for sentence in _sentences(body):
        candidate = f"{current} {sentence}".strip()
        if current and prefix + len(candidate) > MAX_PASSAGE_CHARS:
            parts.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def _passages(doc_id: str, units: list[_Unit]) -> list[Passage]:
    counters: dict[str, int] = {}
    passages: list[Passage] = []
    for unit in units:
        counters[unit.section] = counters.get(unit.section, 0) + 1
        base_id = f"{unit.section}-{counters[unit.section]}"
        parts = _split_long(unit.body, unit.lead_in)
        for index, part in enumerate(parts, start=1):
            passage_id = base_id if len(parts) == 1 else f"{base_id}-{index}"
            source = f"{unit.lead_in}\n{part}" if unit.lead_in else part
            passages.append(
                Passage(
                    doc_id=doc_id,
                    passage_id=passage_id,
                    kind=unit.kind,
                    heading_path=unit.heading_path,
                    source_text=source,
                    retrieval_text=" > ".join(unit.heading_path) + "\n" + source,
                    line_start=unit.line_start,
                    line_end=unit.line_end,
                    lead_in=unit.lead_in,
                    lead_in_line_start=unit.lead_in_lines[0],
                    lead_in_line_end=unit.lead_in_lines[1],
                    unit_id=base_id,
                )
            )
    ids = [p.passage_id for p in passages]
    if len(ids) != len(set(ids)):
        raise PolicyDocumentError("passage ids are not unique")
    for passage in passages:
        if not PASSAGE_ID_PATTERN.match(passage.passage_id):
            raise PolicyDocumentError(
                f"a heading near line {passage.line_start} gives no usable passage id"
            )
        if len(passage.source_text) > MAX_PASSAGE_CHARS:
            # Never truncate policy wording: a unit that cannot be split at a sentence
            # boundary within the limit needs review.
            raise PolicyDocumentError(
                f"the unit at line {passage.line_start} cannot be split at a sentence "
                f"boundary within {MAX_PASSAGE_CHARS} characters"
            )
    return passages


def _norm(text: str) -> str:
    return re.sub(r"[\s-]+", " ", text.lower())


def _link(passages: list[Passage]) -> tuple[Passage, ...]:
    """Link each declarations line to the provisions that modify or explain it.

    Links are one-way: declarations side -> wording side. A wording or endorsement
    passage does not list the declarations lines that point at it. T2 should decide
    whether retrieval needs the reverse direction (for example, to show the amount
    when an endorsement is retrieved) and derive it from these links if so.
    """
    endorsements = [p for p in passages if p.kind == ENDORSEMENT]
    wording = [p for p in passages if p.heading_path[:1] == ("Policy wording",)]
    forms = [p for p in passages if p.kind == FORM]
    related: dict[str, list[str]] = {p.passage_id: [] for p in passages}
    parts: dict[str, list[Passage]] = {}
    for passage in passages:
        parts.setdefault(passage.unit_id or passage.passage_id, []).append(passage)

    def add(source: Passage, targets: list[Passage]) -> None:
        # A link to any part of a split unit links all of its parts, in order.
        for matched in targets:
            for target in parts.get(matched.unit_id or matched.passage_id, [matched]):
                if (
                    target.passage_id != source.passage_id
                    and target.passage_id not in related[source.passage_id]
                ):
                    related[source.passage_id].append(target.passage_id)

    section_ii = _section_ii_letters(wording)
    deductible_condition = [
        p for p in wording if p.kind == CONDITION and p.body.lower().startswith("deductible:")
    ]
    for passage in passages:
        label = passage.body.split(":", 1)[0]
        if passage.kind == FORM:
            code = _FORM_CODE.match(passage.body)
            if code:
                add(
                    passage,
                    [e for e in endorsements if e.body.startswith(code.group("code") + " ")],
                )
            title = _norm(re.sub(r"^.*?\(\d{2}/\d{2}\) ", "", passage.body))
            add(passage, [w for w in wording if _norm(w.heading_path[-1]) == title])
        elif passage.kind == FORM_DETAIL:
            # Nested bullets sit under the last form row whichever form they belong to,
            # so match the detail's subject to a form title instead of using position.
            matches = _forms_for_detail(label, forms)
            if len(matches) == 1:
                parent = matches[0]
                add(passage, [parent])
                code = _FORM_CODE.match(parent.body)
                if code:
                    add(
                        passage,
                        [e for e in endorsements if e.body.startswith(code.group("code") + " ")],
                    )
        elif passage.kind == DEDUCTIBLE_LINE:
            add(passage, deductible_condition)
            letter = _COVERAGE_LETTER.match(label)
            if letter:
                add(passage, _part_passages(wording, letter.group("letter"), "deductible"))
            peril = _norm(_COVERAGE_LETTER.sub("", label).replace("deductible", "")).strip()
            add(
                passage,
                [
                    e
                    for e in endorsements
                    if peril and peril in _norm(e.body) and "deductible" in e.body.lower()
                ],
            )
        elif passage.kind == COVERAGE_LINE:
            letter = _COVERAGE_LETTER.match(label)
            if letter:
                mark = re.compile(rf"\bCoverage {letter.group('letter')}\b")
                add(
                    passage,
                    [
                        w
                        for w in wording
                        if w.kind == WORDING
                        and w.body.startswith(f"Coverage {letter.group('letter')}")
                    ],
                )
                add(passage, [e for e in endorsements if mark.search(e.body)])
                add(passage, _part_passages(wording, letter.group("letter"), ""))
                add(passage, _naming_coverage(wording, letter.group("letter"), section_ii))
                add(passage, _endorsements_for_subject(label, endorsements))
    return tuple(replace(p, related=tuple(related[p.passage_id])) for p in passages)


def _mentioned_letters(text: str) -> set[str]:
    return {
        letter
        for match in _COVERAGE_MENTION.finditer(text)
        for letter in re.findall(r"[A-Z]", match.group("letters"))
    }


def _section_ii_letters(wording: list[Passage]) -> set[str]:
    """Coverage letters whose own provision sits under a "Section II" heading (E and F)."""
    return {
        found.group("letter")
        for p in wording
        if p.heading_path[-1].startswith("Section II")
        and (found := re.match(r"^Coverage (?P<letter>[A-Z])\b", p.body))
    }


def _naming_coverage(wording: list[Passage], letter: str, section_ii: set[str]) -> list[Passage]:
    """Wording and endorsements that name the coverage, including "Coverages A and B",
    and, for a Section II coverage, those that name Section II."""
    return [
        p
        for p in wording
        if letter in _mentioned_letters(p.body)
        or (letter in section_ii and _SECTION_II.search(p.body))
    ]


def _endorsements_for_subject(label: str, endorsements: list[Passage]) -> list[Passage]:
    """Endorsements whose form title names the coverage's subject, for example
    "C. Personal property" -> JV-HO 61 Scheduled Personal Property."""
    subject = _norm(_COVERAGE_LETTER.sub("", label).split(",", 1)[0]).strip()
    if not subject:
        return []
    pattern = re.compile(rf"\b{re.escape(subject)}\b")
    found = []
    for endorsement in endorsements:
        title = re.match(r"^JV-[^(]+\(\d{2}/\d{2}\) (?P<title>[^:]+):", endorsement.body)
        if title and pattern.search(_norm(title.group("title"))):
            found.append(endorsement)
    return found


_GENERIC_DETAIL_WORDS = {"limit", "item", "amount"}


def _forms_for_detail(label: str, forms: list[Passage]) -> list[Passage]:
    """Forms whose title contains the detail's subject as whole words.

    "Water backup limit" -> "water backup" -> JV-HO 208 Water Backup and Sump Discharge.
    The caller links only when exactly one form matches; it never guesses.
    """
    words = [w for w in _norm(label).split() if w not in _GENERIC_DETAIL_WORDS]
    if not words:
        return []
    subject = re.compile(rf"\b{re.escape(' '.join(words))}\b")
    return [f for f in forms if subject.search(_norm(re.sub(r"^.*?\(\d{2}/\d{2}\) ", "", f.body)))]


def _part_passages(wording: list[Passage], letter: str, must_contain: str) -> list[Passage]:
    """Auto policy wording under "Part <letter>:", optionally only passages naming a term."""
    found = []
    for passage in wording:
        heading = passage.heading_path[-1]
        part = _PART_LETTER.match(heading)
        if part and part.group("letter") == letter and must_contain in passage.body.lower():
            found.append(passage)
    return found
