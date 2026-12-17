"""T1: policy document catalog, chunking, stable ids, related passages, resolver, report.

No network and no model calls. Synthetic documents are written to temporary folders.
"""

from __future__ import annotations

import re
import shutil
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.config import FIXTURES_DIR
from app.modernization.policy_documents import (
    AMBIGUOUS_MESSAGE,
    MAX_PASSAGE_CHARS,
    NO_DOCUMENT_MESSAGE,
    PASSAGE_ID_PATTERN,
    Ambiguous,
    NoDocument,
    Passage,
    PolicyCatalog,
    PolicyDocumentError,
    Resolved,
    parse_document,
    passages_for,
    policy_number_for,
)
from app.seed import CLAIMS, POLICIES
from scripts.policy_missing_documents import build_report, read_polaris_terms

DOCS = FIXTURES_DIR / "policy_documents"
LEAD_IN = "We do not insure loss caused by:"


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(DOCS)


def synthetic(
    doc_id: str,
    policy: str,
    start: str,
    end: str,
    *,
    replaces: str | None = None,
    effective: str | None = None,
    exclusion: str = "Flood, surface water, waves or tidal water.",
    wording: str = "We will provide the insurance described in this policy.",
) -> str:
    kind = "Amended declarations" if replaces else "Declarations"
    header = f"- **Document:** {doc_id}\n- **Document type:** {kind} and policy wording\n"
    header += "- **Declarations issued:** 01/01/2026\n"
    if replaces:
        header += f"- **Replaces:** {replaces}\n"
        reason = f"Coverage A increased, effective {effective}." if effective else "Changed."
        header += f"- **Reason for this version:** {reason}\n"
    return f"""# Juniper Vale Mutual - Homeowners policy {policy}

> Synthetic test document.

{header}
## Declarations

| Item | Detail |
| --- | --- |
| Policy number | {policy} |
| Named insured | Test Person |
| Residence premises | 1 Test Road, Testville, OR |
| Policy period | {start} to {end}, 12:01 a.m. standard time at the residence premises |
| Policy form | JV-HO 3 (01/24) Homeowners Special Form |

### Coverages and limits

| Coverage | Limit |
| --- | --- |
| A. Dwelling | $100,000 |

### Deductibles

- All perils: $1,000

### Forms and endorsements

- JV-HO 3 (01/24) Homeowners Special Form

**Annual premium:** $500

## Policy wording

### Agreement

{wording}

### Section I: Exclusions

{LEAD_IN}

1. {exclusion}
2. Neglect.

### Section I: Conditions

- **Deductible:** we pay only the part of each loss that is over the deductible.
"""


def write(folder: Path, doc_id: str, text: str) -> None:
    (folder / f"{doc_id}.md").write_text(text, encoding="utf-8")


# AC1: catalog


def test_every_document_in_the_folder_loads(catalog):
    files = [p for p in DOCS.rglob("*.md") if p.name.lower() != "readme.md"]
    assert len(catalog.documents) == len(files)
    assert {p.stem for p in files} == set(catalog.documents)
    assert catalog.flags == []


def test_an_added_document_is_catalogued_resolved_and_reported(tmp_path, catalog):
    folder = tmp_path / "docs"
    shutil.copytree(DOCS, folder)
    write(
        folder / "corpus",
        "JVM-DOC-HO-99001-2026",
        synthetic("JVM-DOC-HO-99001-2026", "JVM-HO-99001", "01/01/2026", "12/31/2026"),
    )
    reloaded = PolicyCatalog.load(folder)
    assert len(reloaded.documents) == len(catalog.documents) + 1
    added = reloaded.documents["JVM-DOC-HO-99001-2026"]
    assert added.passages
    result = reloaded.resolve("JVM-HO-99001", date(2026, 6, 1))
    assert isinstance(result, Resolved) and result.document.doc_id == "JVM-DOC-HO-99001-2026"
    report = build_report(reloaded, CLAIMS, [], date(2026, 6, 1))
    assert f"Documents in the indexed sample: {len(catalog.documents) + 1}" in report
    for doc_id, document in catalog.documents.items():
        assert [p.passage_id for p in reloaded.documents[doc_id].passages] == [
            p.passage_id for p in document.passages
        ]


@pytest.mark.parametrize(
    ("files", "code"),
    [
        (
            [("JVM-DOC-HO-90001-2026-A1", "JVM-HO-90001", "JVM-DOC-HO-90001-2026", "03/01/2026")],
            "missing_replaces_target",
        ),
        (
            [
                ("JVM-DOC-HO-90002-2026", "JVM-HO-90002", None, None),
                ("JVM-DOC-HO-90002-2026-A1", "JVM-HO-90002", "JVM-DOC-HO-90002-2026", "03/01/2026"),
                ("JVM-DOC-HO-90002-2026-A2", "JVM-HO-90002", "JVM-DOC-HO-90002-2026", "03/01/2026"),
            ],
            "same_effective_date",
        ),
        (
            [("JVM-DOC-HO-90003-2026-A1", "JVM-HO-90003", "JVM-DOC-HO-90003-2026", None)],
            "missing_effective_date",
        ),
    ],
)
def test_catalog_flags_version_problems(tmp_path, files, code):
    for doc_id, policy, replaces, effective in files:
        text = synthetic(
            doc_id, policy, "01/01/2026", "12/31/2026", replaces=replaces, effective=effective
        )
        write(tmp_path, doc_id, text)
    flags = PolicyCatalog.load(tmp_path).flags
    assert code in {flag.code for flag in flags}


def test_catalog_flags_overlapping_terms(tmp_path):
    write(
        tmp_path,
        "JVM-DOC-HO-90004-2026",
        synthetic("JVM-DOC-HO-90004-2026", "JVM-HO-90004", "01/01/2026", "12/31/2026"),
    )
    write(
        tmp_path,
        "JVM-DOC-HO-90004-2027",
        synthetic("JVM-DOC-HO-90004-2027", "JVM-HO-90004", "12/31/2026", "12/30/2027"),
    )
    assert "overlapping_terms" in {flag.code for flag in PolicyCatalog.load(tmp_path).flags}


def test_an_invalid_document_is_flagged_and_its_policy_never_resolved(tmp_path):
    text = synthetic("JVM-DOC-HO-90005-2026", "JVM-HO-90005", "01/01/2026", "12/31/2026")
    write(tmp_path, "JVM-DOC-HO-90005-2026", text.replace("01/01/2026 to", "13/01/2026 to"))
    loaded = PolicyCatalog.load(tmp_path)
    assert "invalid_document" in {flag.code for flag in loaded.flags}
    assert isinstance(loaded.resolve("JVM-HO-90005", date(2026, 6, 1)), Ambiguous)


# AC2: chunking


def test_each_structural_unit_is_one_passage(catalog):
    ids = [p.passage_id for p in catalog.documents["JVM-DOC-HO-20481-2026"].passages]
    assert [i for i in ids if i.startswith("coverages-")] == [f"coverages-{n}" for n in range(1, 7)]
    assert [i for i in ids if i.startswith("deductibles-")] == ["deductibles-1"]
    assert [i for i in ids if i.startswith("forms-")] == ["forms-1", "forms-2"]
    assert [i for i in ids if i.startswith("exclusions-")] == [
        f"exclusions-{n}" for n in range(1, 6)
    ]
    assert [i for i in ids if i.startswith("conditions-")] == [
        f"conditions-{n}" for n in range(1, 5)
    ]
    assert "declarations-1" in ids and "premium-1" in ids


def test_exclusions_keep_their_lead_in(catalog):
    for document in catalog.documents.values():
        for passage in document.passages:
            if passage.passage_id.startswith("exclusions-"):
                assert passage.source_text.startswith(LEAD_IN)
                assert LEAD_IN in passage.retrieval_text


def test_no_body_text_is_repeated_and_only_the_lead_in_is_shared(catalog):
    for document in catalog.documents.values():
        bodies = [p.body for p in document.passages]
        assert len(bodies) == len(set(bodies)), document.doc_id
        assert all(p.lead_in in ("", LEAD_IN) for p in document.passages)
        assert not any(p.body.startswith(LEAD_IN) for p in document.passages)


def test_a_combined_auto_paragraph_is_split_into_its_clauses(catalog):
    document = catalog.documents["JVM-DOC-PA-18732-2026"]
    part_d = [p for p in document.passages if p.heading_path[-1].startswith("Part D:")]
    assert [p.kind for p in part_d] == ["wording", "definition", "exclusion", "wording"]
    assert part_d[1].body.startswith("Collision means")
    assert part_d[2].body.startswith("We do not pay")
    source = (DOCS / "JVM-DOC-PA-18732-2026.md").read_text(encoding="utf-8").splitlines()
    assert " ".join(p.body for p in part_d) == source[part_d[0].line_start - 1]


def test_a_unit_over_the_limit_is_split_at_sentences_with_sub_ids():
    sentence = "Water that enters through an opening made by a covered peril is not excluded. "
    long_item = (sentence * 14).strip()
    text = synthetic(
        "JVM-DOC-HO-90006-2026", "JVM-HO-90006", "01/01/2026", "12/31/2026", exclusion=long_item
    )
    document = parse_document(text, source_name="JVM-DOC-HO-90006-2026.md")
    parts = [p for p in document.passages if p.passage_id.startswith("exclusions-1-")]
    assert [p.passage_id for p in parts] == ["exclusions-1-1", "exclusions-1-2"]
    assert all(len(p.source_text) <= MAX_PASSAGE_CHARS for p in parts)
    assert all(p.source_text.startswith(LEAD_IN) for p in parts)
    assert all(p.body.endswith(".") for p in parts)


def test_every_corpus_passage_is_within_the_limit(catalog):
    passages = [p for d in catalog.documents.values() for p in d.passages]
    longest = max(len(p.source_text) for p in passages)
    print(f"passages={len(passages)} longest={longest}")  # recorded in the T5 findings
    assert longest <= MAX_PASSAGE_CHARS


# AC3: stable ids


def test_passage_ids_are_url_safe_and_unique_in_each_document(catalog):
    for document in catalog.documents.values():
        ids = [p.passage_id for p in document.passages]
        assert len(ids) == len(set(ids)), document.doc_id
        assert all(PASSAGE_ID_PATTERN.match(i) for i in ids), document.doc_id


def test_ids_are_identical_across_two_loads():
    first = PolicyCatalog.load(DOCS)
    second = PolicyCatalog.load(DOCS)
    for doc_id, document in first.documents.items():
        assert document.passages == second.documents[doc_id].passages


# AC4: related passages


def test_wind_hail_deductible_links_to_its_endorsement(catalog):
    document = catalog.documents["JVM-DOC-HO-36699-2026"]
    row = next(p for p in document.passages if p.body.startswith("Windstorm or hail:"))
    linked = [document.passage(i) for i in row.related]
    assert any(p.body.startswith("JV-HO 312 (01/24) Windstorm or Hail Deductible") for p in linked)


def test_all_perils_deductible_links_to_the_deductible_condition(catalog):
    document = catalog.documents["JVM-DOC-HO-20481-2026"]
    row = next(p for p in document.passages if p.body.startswith("All perils:"))
    linked = [document.passage(i) for i in row.related]
    assert any(p.body.startswith("Deductible:") for p in linked)


def test_every_declarations_amount_line_has_a_link_where_a_provision_exists(catalog):
    document = catalog.documents["JVM-DOC-HO-20481-2026"]
    dwelling = next(p for p in document.passages if p.body.startswith("A. Dwelling"))
    assert any(document.passage(i).body.startswith("Coverage A") for i in dwelling.related)


def _linked_bodies(document, label: str) -> list[str]:
    line = next(
        p for p in document.passages if p.kind == "coverage_line" and p.body.startswith(label)
    )
    return [document.passage(i).body for i in line.related]


def test_coverage_lines_link_the_provisions_that_modify_them(catalog):
    """Expectations come from the source text, not from the implementation's rules."""
    homeowners = [d for d in catalog.documents.values() if "-HO-" in d.doc_id]
    for document in homeowners:
        source = _source(document.doc_id)
        for label in ("A. ", "B. "):
            linked = _linked_bodies(document, label)
            assert any(b.startswith("Coverages A and B insure") for b in linked), document.doc_id
            assert any(b.startswith("Loss settlement:") for b in linked), document.doc_id
        assert any(b.startswith("Coverage C insures") for b in _linked_bodies(document, "C. "))
        if "**JV-HO 42 (" in source:  # extends Coverage B and Section II
            for label in ("B. ", "E. ", "F. "):
                assert any(b.startswith("JV-HO 42 ") for b in _linked_bodies(document, label))
        if "**JV-HO 61 (" in source:  # scheduled personal property
            assert any(b.startswith("JV-HO 61 ") for b in _linked_bodies(document, "C. "))
    assert sum("**JV-HO 42 (" in _source(d.doc_id) for d in homeowners) > 0


def test_coverage_links_do_not_overreach(catalog):
    document = catalog.documents["JVM-DOC-HO-30682-2023"]
    # "Coverage A, Dwelling" names Coverage A only, not D.
    assert not any(b.startswith("Coverage A,") for b in _linked_bodies(document, "D. "))
    assert not any(b.startswith("JV-HO 42 ") for b in _linked_bodies(document, "A. "))
    auto = catalog.documents["JVM-DOC-PA-18732-2026"]
    # No auto wording for these lines exists, so none is inferred.
    assert _linked_bodies(auto, "B. ") == [] and _linked_bodies(auto, "C. ") == []


# AC9: amounts


def _passage(text: str) -> Passage:
    return Passage("JVM-DOC-HO-00000-2026", "x-1", "endorsement", ("x",), text, text, 1, 1)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A deductible of 10% of the Coverage A limit applies.", True),
        ("We pay 2.5% of the dwelling limit.", True),
        ("Coverage A: $250,000", True),
        ("The fabric is 100% wool.", False),
        ("There is a 5% chance of rain.", False),
        ("We look at 50% of the time records.", False),
        ("Notice within 30 days and 60 days.", False),
    ],
)
def test_financial_amounts_are_told_apart_from_other_numbers(text, expected):
    assert _passage(text).has_amount is expected


def test_every_percentage_deductible_in_the_corpus_is_an_amount(catalog):
    found = [
        p for d in catalog.documents.values() for p in d.passages if "% of the Coverage" in p.body
    ]
    expected = sum(_source(d).count("% of the Coverage") for d in catalog.documents)
    assert len(found) == expected > 0
    assert all(p.has_amount for p in found)


# AC1, AC10 and AC11: ingestion boundary


def test_an_unreadable_file_is_flagged_and_its_policy_is_not_resolved(tmp_path):
    base = "JVM-DOC-HO-90053-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90053", "01/01/2026", "12/31/2026"))
    (tmp_path / f"{base}-A1.md").write_bytes(b"\xff\xfe\x00 not utf-8")
    loaded = PolicyCatalog.load(tmp_path)
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    assert isinstance(loaded.resolve("JVM-HO-90053", date(2026, 6, 1)), Ambiguous)


def test_a_file_outside_the_approved_folder_is_not_read(tmp_path, monkeypatch):
    folder = tmp_path / "approved"
    folder.mkdir()
    outside = tmp_path / "elsewhere" / "JVM-DOC-HO-90054-2026.md"
    outside.parent.mkdir()
    outside.write_text(
        synthetic("JVM-DOC-HO-90054-2026", "JVM-HO-90054", "01/01/2026", "12/31/2026"),
        encoding="utf-8",
    )
    link = folder / outside.name
    try:
        link.symlink_to(outside)
    except OSError:
        # Windows without the symlink privilege: a plain copy whose resolved path is
        # outside the folder stands in for the link.
        shutil.copy(outside, link)
        real_resolve = Path.resolve

        def resolve(self, strict=False):
            return outside if self == link else real_resolve(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
    loaded = PolicyCatalog.load(folder)
    assert loaded.documents == {}
    assert [f.code for f in loaded.flags] == ["outside_folder"]
    assert isinstance(loaded.resolve("JVM-HO-90054", date(2026, 6, 1)), Ambiguous)


NESTED_FORMS = {"Water backup limit": "JV-HO 208", "Scheduled item": "JV-HO 61"}


def test_every_nested_bullet_links_to_the_form_it_describes(catalog):
    details = [
        (d, p) for d in catalog.documents.values() for p in d.passages if p.kind == "form_detail"
    ]
    assert len(details) == 100
    for document, passage in details:
        code = NESTED_FORMS[passage.body.split(":", 1)[0]]
        linked = [document.passage(i) for i in passage.related]
        assert linked, (document.doc_id, passage.passage_id)
        assert linked[0].kind == "form" and linked[0].body.startswith(code + " ")
        assert all(p.body.startswith(code + " ") for p in linked), document.doc_id
        assert any(p.kind == "endorsement" for p in linked), document.doc_id


def _with_forms(text: str, forms: str) -> str:
    """Replace the form rows and attach a provision for every declared non-base form."""
    attached = [
        f"- **{row[2:]}:** Synthetic endorsement wording."
        for row in forms.splitlines()
        if row.startswith("- JV-") and not row.startswith("- JV-HO 3 ")
    ]
    text = text.replace("- JV-HO 3 (01/24) Homeowners Special Form\n", forms)
    if attached:
        text += "\n### Endorsements attached\n\n" + "\n".join(attached) + "\n"
    return text


def test_a_nested_bullet_under_another_form_links_by_subject():
    text = _with_forms(
        synthetic("JVM-DOC-HO-90012-2026", "JVM-HO-90012", "01/01/2026", "12/31/2026"),
        "- JV-HO 3 (01/24) Homeowners Special Form\n"
        "- JV-HO 208 (01/24) Water Backup and Sump Discharge\n"
        "- JV-HO 54 (01/24) Earthquake\n"
        "  - Water backup limit: $5,000\n",
    )
    document = parse_document(text)
    detail = next(p for p in document.passages if p.kind == "form_detail")
    assert [document.passage(i).body for i in detail.related] == [
        "JV-HO 208 (01/24) Water Backup and Sump Discharge",
        "JV-HO 208 (01/24) Water Backup and Sump Discharge: Synthetic endorsement wording.",
    ]


@pytest.mark.parametrize(
    ("forms", "label"),
    [
        (  # no form names the subject
            "- JV-HO 3 (01/24) Homeowners Special Form\n  - Boat limit: $1,000\n",
            "no match",
        ),
        (  # two forms name the subject
            "- JV-HO 3 (01/24) Homeowners Special Form\n"
            "- JV-HO 208 (01/24) Water Backup and Sump Discharge\n"
            "- JV-HO 209 (01/24) Water Backup Extension\n"
            "  - Water backup limit: $5,000\n",
            "two matches",
        ),
        (  # only generic words
            "- JV-HO 3 (01/24) Homeowners Special Form\n  - Limit: $1,000\n",
            "generic label",
        ),
    ],
    ids=["no-match", "two-matches", "generic-label"],
)
def test_a_nested_bullet_without_one_matching_form_gets_no_link(forms, label):
    text = _with_forms(
        synthetic("JVM-DOC-HO-90013-2026", "JVM-HO-90013", "01/01/2026", "12/31/2026"), forms
    )
    detail = next(p for p in parse_document(text).passages if p.kind == "form_detail")
    assert detail.related == (), label


# AC2: every source line is covered and lead-in lines are cited


def _content_lines(path: Path) -> list[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index("## Declarations")
    found = []
    for number, line in enumerate(lines[start:], start=start + 1):
        text = line.strip()
        if not text or text.startswith(("#", ">")):
            continue
        if text.startswith("|") and (
            set(text) <= {"|", "-", " "} or text.split("|")[1].strip() in {"Item", "Coverage"}
        ):
            continue
        found.append((number, text))
    return found


def test_every_content_line_is_covered_by_a_passage_or_its_lead_in(catalog):
    for document in catalog.documents.values():
        covered: set[int] = set()
        for p in document.passages:
            covered.update(range(p.line_start, p.line_end + 1))
            if p.lead_in:
                covered.update(range(p.lead_in_line_start, p.lead_in_line_end + 1))
        path = next(DOCS.rglob(f"{document.doc_id}.md"))
        missing = [n for n, _ in _content_lines(path) if n not in covered]
        assert missing == [], (document.doc_id, missing)


def test_lead_in_line_range_points_at_the_lead_in_text(catalog):
    for document in catalog.documents.values():
        lines = next(DOCS.rglob(f"{document.doc_id}.md")).read_text(encoding="utf-8").splitlines()
        for p in document.passages:
            if not p.lead_in:
                assert (p.lead_in_line_start, p.lead_in_line_end) == (0, 0)
                continue
            assert 0 < p.lead_in_line_start <= p.lead_in_line_end < p.line_start
            cited = lines[p.lead_in_line_start - 1 : p.lead_in_line_end]
            assert " ".join(line.strip() for line in cited) == p.lead_in, p.passage_id


def _source(doc_id: str) -> str:
    return next(DOCS.rglob(f"{doc_id}.md")).read_text(encoding="utf-8")


def test_combined_coverage_provisions_are_separate_passages(catalog):
    checked = 0
    for document in catalog.documents.values():
        lines = _source(document.doc_id).splitlines()
        for number, line in enumerate(lines, start=1):
            if "Coverages A and B insure" in line and "Coverage C insures" in line:
                at_line = [p for p in document.passages if p.line_start == number]
                assert [p.body[:20] for p in at_line] == [
                    "Coverages A and B in",
                    "Coverage C insures a",
                ], document.doc_id
                assert " ".join(p.body for p in at_line) == line
                checked += 1
    assert checked == sum("-HO-" in d for d in catalog.documents)


def test_heading_capitalisation_does_not_change_the_passages():
    text = synthetic("JVM-DOC-HO-90050-2026", "JVM-HO-90050", "01/01/2026", "12/31/2026")
    original = parse_document(text)
    varied = parse_document(
        text.replace("## Policy wording", "## Policy Wording").replace(
            "### Coverages and limits", "### Coverages And Limits"
        )
    )
    assert [(p.passage_id, p.body) for p in varied.passages] == [
        (p.passage_id, p.body) for p in original.passages
    ]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda t: t + "\n## Notes\n\nSomething the parser does not know.\n", "unsupported"),
        (lambda t: t.replace("### Coverages and limits", "### Coverage and limits"), "required"),
        (
            lambda t: t.replace("| A. Dwelling | $100,000 |", "| A. Dwelling | $100,000 | x |"),
            "unsupported",
        ),
        (lambda t: t.replace("### Section I: Exclusions", "### ***"), "passage id"),
    ],
    ids=["unknown-section", "renamed-section", "table-shape", "empty-slug"],
)
def test_content_the_parser_cannot_place_rejects_the_document(mutate, message):
    text = mutate(synthetic("JVM-DOC-HO-90051-2026", "JVM-HO-90051", "01/01/2026", "12/31/2026"))
    with pytest.raises(PolicyDocumentError, match=message):
        parse_document(text)


def test_a_single_sentence_over_the_limit_rejects_the_document():
    sentence = (
        "Water " + "that enters through an opening made by a covered peril " * 15 + "is covered."
    )
    text = synthetic(
        "JVM-DOC-HO-90052-2026", "JVM-HO-90052", "01/01/2026", "12/31/2026", exclusion=sentence
    )
    with pytest.raises(PolicyDocumentError, match="cannot be split"):
        parse_document(text)


# AC5 and AC6: resolver


@pytest.mark.parametrize("claim", CLAIMS, ids=[c["claim_number"] for c in CLAIMS])
def test_seeded_claims_resolve_to_their_expected_document(catalog, claim):
    expected = {
        "JVM-CL-250871": "JVM-DOC-HO-17254-2024",
        "JVM-CL-250902": "JVM-DOC-HO-19307-2025",
        "JVM-CL-260014": "JVM-DOC-HO-20481-2026",
        "JVM-CL-260015": "JVM-DOC-PA-18732-2026",
        "JVM-CL-260016": "JVM-DOC-HO-19307-2025",
    }[claim["claim_number"]]
    result = catalog.resolve(claim["policy"], date.fromisoformat(claim["incident_date"]))
    assert isinstance(result, Resolved)
    assert result.document.doc_id == expected


def test_selection_reason_names_the_term_the_version_and_the_later_version(catalog):
    result = catalog.resolve("JVM-HO-20481", date(2026, 10, 24))
    assert isinstance(result, Resolved)
    assert "Policy term 01/01/2026 to 12/31/2026" in result.reason
    assert "JVM-DOC-HO-20481-2026, effective 01/01/2026" in result.reason
    assert "JVM-DOC-HO-20481-2026-A1, effective 10/28/2026, does not apply yet" in result.reason


@pytest.mark.parametrize(
    ("day", "expected", "boundary"),
    [
        (date(2026, 10, 27), "JVM-DOC-HO-20481-2026", False),
        (date(2026, 10, 29), "JVM-DOC-HO-20481-2026-A1", False),
        (date(2026, 12, 31), "JVM-DOC-HO-20481-2026-A1", True),
    ],
)
def test_holloway_dates_around_the_amendment(catalog, day, expected, boundary):
    result = catalog.resolve("JVM-HO-20481", day)
    assert isinstance(result, Resolved)
    assert (result.document.doc_id, result.boundary) == (expected, boundary)


def test_the_amendment_effective_date_is_ambiguous(catalog):
    result = catalog.resolve("JVM-HO-20481", date(2026, 10, 28))
    assert isinstance(result, Ambiguous)
    assert result.message == AMBIGUOUS_MESSAGE
    assert set(result.candidates) == {"JVM-DOC-HO-20481-2026", "JVM-DOC-HO-20481-2026-A1"}


def test_a_day_covered_by_two_terms_is_ambiguous(tmp_path):
    write(
        tmp_path,
        "JVM-DOC-HO-90007-2026",
        synthetic("JVM-DOC-HO-90007-2026", "JVM-HO-90007", "01/01/2026", "12/31/2026"),
    )
    write(
        tmp_path,
        "JVM-DOC-HO-90007-2027",
        synthetic("JVM-DOC-HO-90007-2027", "JVM-HO-90007", "12/31/2026", "12/30/2027"),
    )
    assert isinstance(
        PolicyCatalog.load(tmp_path).resolve("JVM-HO-90007", date(2026, 12, 31)), Ambiguous
    )


def test_a_date_between_terms_has_no_document(tmp_path):
    write(
        tmp_path,
        "JVM-DOC-HO-90008-2025",
        synthetic("JVM-DOC-HO-90008-2025", "JVM-HO-90008", "01/01/2025", "06/30/2025"),
    )
    write(
        tmp_path,
        "JVM-DOC-HO-90008-2026",
        synthetic("JVM-DOC-HO-90008-2026", "JVM-HO-90008", "01/01/2026", "12/31/2026"),
    )
    result = PolicyCatalog.load(tmp_path).resolve("JVM-HO-90008", date(2025, 9, 1))
    assert isinstance(result, NoDocument)
    assert result.message == NO_DOCUMENT_MESSAGE


def test_two_versions_with_the_same_effective_date_are_ambiguous(tmp_path):
    for doc_id, replaces in [
        ("JVM-DOC-HO-90009-2026", None),
        ("JVM-DOC-HO-90009-2026-A1", "JVM-DOC-HO-90009-2026"),
        ("JVM-DOC-HO-90009-2026-A2", "JVM-DOC-HO-90009-2026"),
    ]:
        text = synthetic(
            doc_id,
            "JVM-HO-90009",
            "01/01/2026",
            "12/31/2026",
            replaces=replaces,
            effective="03/01/2026" if replaces else None,
        )
        write(tmp_path, doc_id, text)
    result = PolicyCatalog.load(tmp_path).resolve("JVM-HO-90009", date(2026, 5, 1))
    assert isinstance(result, Ambiguous)
    assert set(result.candidates) == {"JVM-DOC-HO-90009-2026-A1", "JVM-DOC-HO-90009-2026-A2"}


def test_a_missing_replaces_target_makes_the_term_ambiguous(tmp_path):
    write(
        tmp_path,
        "JVM-DOC-HO-90010-2026-A1",
        synthetic(
            "JVM-DOC-HO-90010-2026-A1",
            "JVM-HO-90010",
            "01/01/2026",
            "12/31/2026",
            replaces="JVM-DOC-HO-90010-2026",
            effective="03/01/2026",
        ),
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert isinstance(loaded.resolve("JVM-HO-90010", date(2026, 5, 1)), Ambiguous)
    assert "missing_replaces_target" in {flag.code for flag in loaded.flags}


def test_an_amendment_with_no_effective_date_makes_its_term_ambiguous(tmp_path):
    base = "JVM-DOC-HO-90011-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90011", "01/01/2026", "12/31/2026"))
    amendment = f"{base}-A1"
    write(
        tmp_path,
        amendment,
        synthetic(amendment, "JVM-HO-90011", "01/01/2026", "12/31/2026", replaces=base),
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert "missing_effective_date" in {flag.code for flag in loaded.flags}
    for day in (date(2026, 1, 1), date(2026, 6, 1), date(2026, 12, 31)):
        result = loaded.resolve("JVM-HO-90011", day)
        assert isinstance(result, Ambiguous), day
        assert set(result.candidates) == {base, amendment}


# AC1 and AC5: document identity and version chains fail closed


def _amend(doc_id, policy, replaces, effective, start="01/01/2026", end="12/31/2026"):
    return synthetic(doc_id, policy, start, end, replaces=replaces, effective=effective)


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        (  # replaces itself
            [("JVM-DOC-HO-90040-2026-A1", "JVM-DOC-HO-90040-2026-A1", "03/01/2026")],
            "replaces itself",
        ),
        (  # circular chain
            [
                ("JVM-DOC-HO-90040-2026-A1", "JVM-DOC-HO-90040-2026-A2", "03/01/2026"),
                ("JVM-DOC-HO-90040-2026-A2", "JVM-DOC-HO-90040-2026-A1", "04/01/2026"),
            ],
            "circular",
        ),
        (  # takes effect outside its term
            [("JVM-DOC-HO-90040-2026-A1", "JVM-DOC-HO-90040-2026", "01/01/2030")],
            "outside its policy term",
        ),
        (  # takes effect before the version it replaces
            [
                ("JVM-DOC-HO-90040-2026-A1", "JVM-DOC-HO-90040-2026", "05/01/2026"),
                ("JVM-DOC-HO-90040-2026-A2", "JVM-DOC-HO-90040-2026-A1", "04/01/2026"),
            ],
            "on or before",
        ),
    ],
    ids=["self", "cycle", "outside-term", "not-after-predecessor"],
)
def test_an_invalid_version_chain_is_flagged_and_its_term_is_not_resolved(tmp_path, files, problem):
    base = "JVM-DOC-HO-90040-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90040", "01/01/2026", "12/31/2026"))
    for doc_id, replaces, effective in files:
        write(tmp_path, doc_id, _amend(doc_id, "JVM-HO-90040", replaces, effective))
    loaded = PolicyCatalog.load(tmp_path)
    chain = [f for f in loaded.flags if f.code == "invalid_version_chain"]
    assert chain and any(problem in f.message for f in chain)
    for day in (date(2026, 1, 1), date(2026, 6, 1), date(2026, 12, 31)):
        assert isinstance(loaded.resolve("JVM-HO-90040", day), Ambiguous), day


def test_a_predecessor_from_another_policy_blocks_both_policies(tmp_path):
    for doc_id, policy in (
        ("JVM-DOC-HO-90041-2026", "JVM-HO-90041"),
        ("JVM-DOC-HO-90042-2026", "JVM-HO-90042"),
    ):
        write(tmp_path, doc_id, synthetic(doc_id, policy, "01/01/2026", "12/31/2026"))
    amendment = "JVM-DOC-HO-90042-2026-A1"
    write(
        tmp_path,
        amendment,
        _amend(amendment, "JVM-HO-90042", "JVM-DOC-HO-90041-2026", "03/01/2026"),
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert "invalid_version_chain" in {f.code for f in loaded.flags}
    for policy in ("JVM-HO-90041", "JVM-HO-90042"):
        assert isinstance(loaded.resolve(policy, date(2026, 6, 1)), Ambiguous), policy


def test_a_predecessor_from_another_term_is_flagged(tmp_path):
    write(
        tmp_path,
        "JVM-DOC-HO-90043-2025",
        synthetic("JVM-DOC-HO-90043-2025", "JVM-HO-90043", "01/01/2025", "12/31/2025"),
    )
    write(
        tmp_path,
        "JVM-DOC-HO-90043-2026",
        synthetic("JVM-DOC-HO-90043-2026", "JVM-HO-90043", "01/01/2026", "12/31/2026"),
    )
    amendment = "JVM-DOC-HO-90043-2026-A1"
    write(
        tmp_path,
        amendment,
        _amend(amendment, "JVM-HO-90043", "JVM-DOC-HO-90043-2025", "03/01/2026"),
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert any("not in the same policy term" in f.message for f in loaded.flags)
    assert isinstance(loaded.resolve("JVM-HO-90043", date(2026, 6, 1)), Ambiguous)


def test_a_conflicting_document_identity_blocks_both_policies(tmp_path):
    """The file and id say JVM-HO-90044; the declarations say JVM-HO-90045."""
    write(
        tmp_path,
        "JVM-DOC-HO-90045-2026",
        synthetic("JVM-DOC-HO-90045-2026", "JVM-HO-90045", "01/01/2026", "12/31/2026"),
    )
    write(
        tmp_path,
        "JVM-DOC-HO-90044-2026",
        synthetic("JVM-DOC-HO-90044-2026", "JVM-HO-90045", "01/01/2026", "12/31/2026"),
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert "JVM-DOC-HO-90044-2026" not in loaded.documents
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    for policy in ("JVM-HO-90044", "JVM-HO-90045"):
        result = loaded.resolve(policy, date(2026, 6, 1))
        assert isinstance(result, Ambiguous), policy
        assert "failed validation" in result.reason


def test_the_reviewers_identity_counterexample_is_refused(tmp_path):
    for name in ("JVM-DOC-HO-20481-2026", "JVM-DOC-HO-20481-2026-A1"):
        text = next(DOCS.rglob(f"{name}.md")).read_text(encoding="utf-8")
        if name.endswith("A1"):
            text = text.replace(
                "| Policy number | JVM-HO-20481 |", "| Policy number | JVM-HO-22118 |"
            )
        write(tmp_path, name, text)
    loaded = PolicyCatalog.load(tmp_path)
    for policy in ("JVM-HO-20481", "JVM-HO-22118"):
        assert isinstance(loaded.resolve(policy, date(2026, 11, 2)), Ambiguous), policy


A1_ID = "JVM-DOC-HO-20481-2026-A1"
BASE_ID = "JVM-DOC-HO-20481-2026"


def test_r1_an_amendment_relabelled_as_the_base_is_refused(tmp_path):
    """Re-review R1: the A1 text under the base id, Replaces removed, loaded alone."""
    text = _source(A1_ID).replace(f"- **Document:** {A1_ID}", f"- **Document:** {BASE_ID}")
    text = text.replace(f"- **Replaces:** {BASE_ID}\n", "")
    assert "Amended declarations" in text and "effective 10/28/2026" in text
    write(tmp_path, BASE_ID, text)
    loaded = PolicyCatalog.load(tmp_path)
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    assert "amended version metadata disagrees" in loaded.flags[0].message
    result = loaded.resolve("JVM-HO-20481", date(2026, 10, 24))
    assert isinstance(result, Ambiguous)  # never the amended $435,000 wording


@pytest.mark.parametrize(
    ("doc_id", "mutate"),
    [
        (  # amended document type on a base document
            BASE_ID,
            lambda t: t.replace(
                "**Document type:** Declarations and", "**Document type:** Amended declarations and"
            ),
        ),
        (  # base document type on an amended document
            A1_ID,
            lambda t: t.replace(
                "**Document type:** Amended declarations and", "**Document type:** Declarations and"
            ),
        ),
        (  # a reason with an effective date on a base document
            BASE_ID,
            lambda t: t.replace(
                "- **Declarations issued:**",
                "- **Reason for this version:** Coverage A increased, effective 03/01/2026.\n"
                "- **Declarations issued:**",
            ),
        ),
        (  # an amended document with no reason
            A1_ID,
            lambda t: re.sub(r"- \*\*Reason for this version:\*\*[^\n]*\n", "", t),
        ),
        (  # two effective dates in one reason
            A1_ID,
            lambda t: t.replace(
                "effective 10/28/2026.", "effective 10/28/2026. Roof, effective 12/01/2026."
            ),
        ),
    ],
    ids=[
        "amended-type-on-base",
        "base-type-on-amendment",
        "reason-on-base",
        "no-reason",
        "two-dates",
    ],
)
def test_r1_amendment_metadata_must_agree(doc_id, mutate):
    text = mutate(_source(doc_id))
    assert text != _source(doc_id)
    with pytest.raises(
        PolicyDocumentError, match="amended version metadata|more than one effective"
    ):
        parse_document(text, source_name=f"{doc_id}.md")


@pytest.mark.parametrize(
    ("original", "duplicate"),
    [
        (
            "| Policy number | JVM-HO-20481 |",
            "| Policy number | JVM-HO-22118 |\n| Policy number | JVM-HO-20481 |",
        ),
        (
            "| Policy period | 01/01/2026 to 12/31/2026,",
            "| Policy period | 01/01/2027 to 12/31/2027, x |\n"
            "| Policy period | 01/01/2026 to 12/31/2026,",
        ),
    ],
    ids=["policy-number", "policy-period"],
)
def test_r2_duplicate_identity_declarations_are_refused(tmp_path, original, duplicate):
    """Re-review R2: the conflicting value first, the matching value last."""
    for doc_id in (BASE_ID, A1_ID):
        text = _source(doc_id)
        if doc_id == A1_ID:
            assert original in text
            text = text.replace(original, duplicate, 1)
        write(tmp_path, doc_id, text)
    loaded = PolicyCatalog.load(tmp_path)
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    assert "more than once" in loaded.flags[0].message
    # Both policies the duplicate rows name fail closed.
    named = {"JVM-HO-20481"} | ({"JVM-HO-22118"} if "22118" in duplicate else set())
    for policy in named:
        assert isinstance(loaded.resolve(policy, date(2026, 11, 2)), Ambiguous), policy


@pytest.mark.parametrize(
    "order",
    [("JVM-HO-19307", "JVM-HO-20481"), ("JVM-HO-20481", "JVM-HO-19307")],
    ids=["other-policy-first", "other-policy-last"],
)
def test_duplicate_policy_rows_block_every_named_policy_in_either_order(tmp_path, order):
    """Re-review P2-02: JVM-HO-19307 has its own valid documents on 10/28/2026."""
    other = sorted(DOCS.rglob("JVM-DOC-HO-19307-*.md"))
    assert other
    for path in other:
        shutil.copy(path, tmp_path / path.name)
    write(tmp_path, BASE_ID, _source(BASE_ID))
    # Without the malformed file, JVM-HO-19307 resolves on this date.
    assert isinstance(
        PolicyCatalog.load(tmp_path).resolve("JVM-HO-19307", date(2026, 10, 28)), Resolved
    )
    rows = "\n".join(f"| Policy number | {policy} |" for policy in order)
    write(tmp_path, A1_ID, _source(A1_ID).replace("| Policy number | JVM-HO-20481 |", rows))
    loaded = PolicyCatalog.load(tmp_path)
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    for policy in ("JVM-HO-19307", "JVM-HO-20481"):
        result = loaded.resolve(policy, date(2026, 10, 28))
        assert isinstance(result, Ambiguous), policy
        assert "failed validation" in result.reason


def test_a_long_endorsement_is_split_validated_and_linked_as_one_provision(tmp_path):
    """Re-review P2-01: a valid JV-HO 312 provision over 800 characters."""
    doc_id = "JVM-DOC-HO-30682-2023"
    sentence = (
        " The windstorm or hail deductible applies once to each storm event, whichever "
        "building or structure is damaged."
    )
    text = _source(doc_id).replace(
        "in place of the all-perils deductible.\n",
        "in place of the all-perils deductible." + sentence * 6 + "\n",
    )
    document = parse_document(text, source_name=f"{doc_id}.md")
    unit = next(
        p.unit_id
        for p in document.passages
        if p.kind == "endorsement" and p.body.startswith("JV-HO 312 (01/24) Wind")
    )
    parts = [p for p in document.passages if p.unit_id == unit]
    assert [p.passage_id for p in parts] == [f"{unit}-1", f"{unit}-2"]
    assert all(len(p.source_text) <= MAX_PASSAGE_CHARS for p in parts)
    source_line = next(line for line in text.splitlines() if line.startswith("- **JV-HO 312"))
    assert " ".join(p.body for p in parts) == source_line[2:].replace("**", "")
    part_ids = [p.passage_id for p in parts]
    form = next(p for p in document.passages if p.kind == "form" and p.body.startswith("JV-HO 312"))
    wind = next(p for p in document.passages if p.body.startswith("Windstorm or hail:"))
    for line in (form, wind):
        linked = list(line.related)
        assert linked[linked.index(part_ids[0]) : linked.index(part_ids[0]) + 2] == part_ids
    write(tmp_path, doc_id, text)
    loaded = PolicyCatalog.load(tmp_path)
    assert loaded.flags == []
    assert isinstance(loaded.resolve("JVM-HO-30682", date(2023, 6, 1)), Resolved)


# Architecture review F01-F04 (my_project t1.md, 2026-12-16 17:31)

HO_36699 = "JVM-DOC-HO-36699-2026"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda t: t.replace(f"\n{LEAD_IN}\n", f"\n> {LEAD_IN}\n"), "unsupported|lead-in"),
        (lambda t: t.replace(f"\n{LEAD_IN}\n\n", "\n"), "no lead-in"),
        (
            lambda t: t.replace(
                "We will provide the insurance described",
                "> We will provide the insurance described",
            ),
            "unsupported",
        ),
    ],
    ids=["blockquoted-lead-in", "missing-lead-in", "blockquoted-wording"],
)
def test_f01_exclusion_wording_is_never_dropped(mutate, message):
    text = mutate(synthetic("JVM-DOC-HO-90060-2026", "JVM-HO-90060", "01/01/2026", "12/31/2026"))
    with pytest.raises(PolicyDocumentError, match=message):
        parse_document(text)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda t: t.replace(f"\n{LEAD_IN}\n", f"\n> {LEAD_IN}\n"),
        lambda t: t.replace(f"\n{LEAD_IN}\n\n", "\n"),
    ],
    ids=["blockquoted", "removed"],
)
def test_f01_reviewers_exclusion_counterexamples_are_refused(tmp_path, mutate):
    text = mutate(_source(HO_36699))
    assert text != _source(HO_36699)
    write(tmp_path, HO_36699, text)
    loaded = PolicyCatalog.load(tmp_path)
    assert [f.code for f in loaded.flags] == ["invalid_document"]
    assert isinstance(loaded.resolve("JVM-HO-36699", date(2026, 6, 1)), Ambiguous)


def test_f01_standalone_exclusions_and_the_notice_blockquote_stay_valid(catalog):
    auto = catalog.documents["JVM-DOC-PA-18732-2026"]
    standalone = [p for p in auto.passages if p.kind == "exclusion"]
    assert standalone and all(p.body.startswith("We do not") and not p.lead_in for p in standalone)
    assert _source(auto.doc_id).splitlines()[2].startswith(">")  # notice above the sections
    listed = [
        p
        for d in catalog.documents.values()
        for p in d.passages
        if p.passage_id.startswith("exclusions-")
    ]
    assert listed and all(p.lead_in == LEAD_IN for p in listed)


def test_f02_a_malformed_effective_date_is_not_truncated(tmp_path):
    write(tmp_path, BASE_ID, _source(BASE_ID))
    write(
        tmp_path, A1_ID, _source(A1_ID).replace("effective 10/28/2026.", "effective 10/28/20260.")
    )
    loaded = PolicyCatalog.load(tmp_path)
    assert loaded.documents[A1_ID].effective_date is None
    assert "missing_effective_date" in {f.code for f in loaded.flags}
    assert isinstance(loaded.resolve("JVM-HO-20481", date(2026, 11, 1)), Ambiguous)


@pytest.mark.parametrize(
    ("period", "message"),
    [
        ("01/01/2026 to 12/31/2026 or 01/01/2027 to 12/31/2027", "more than one date range"),
        ("01/01/2026 to 12/31/20260", "malformed policy period"),
    ],
    ids=["two-ranges", "long-year"],
)
def test_f02_a_policy_period_must_be_one_well_formed_range(period, message):
    text = _source(BASE_ID).replace("01/01/2026 to 12/31/2026,", f"{period},")
    assert text != _source(BASE_ID)
    with pytest.raises(PolicyDocumentError, match=message):
        parse_document(text, source_name=f"{BASE_ID}.md")


def test_f03_two_policy_form_rows_are_refused():
    row = "| Policy form | JV-HO 3 (01/24) Homeowners Special Form |"
    text = _source(BASE_ID).replace(
        row, row + "\n| Policy form | JV-HO 3 (07/19) Homeowners Special Form |"
    )
    assert text != _source(BASE_ID)
    with pytest.raises(PolicyDocumentError, match="policy form more than once"):
        parse_document(text, source_name=f"{BASE_ID}.md")


def test_f03_a_wording_heading_satisfies_only_a_state_amendatory_form():
    """JV-HO 312 retitled "Agreement" and its provision removed: the general Agreement
    section must not stand in for the missing endorsement."""
    source = _source(HO_36699)
    attached = next(line for line in source.splitlines() if line.startswith("- **JV-HO 312")) + "\n"
    text = source.replace(
        "- JV-HO 312 (01/24) Windstorm or Hail Deductible", "- JV-HO 312 (01/24) Agreement"
    ).replace(attached, "")
    assert text.count("JV-HO 312") == 1
    with pytest.raises(PolicyDocumentError, match="no attached provision"):
        parse_document(text, source_name=f"{HO_36699}.md")


def test_f04_competing_versions_list_the_preceding_version_on_their_effective_date(tmp_path):
    base = "JVM-DOC-HO-90061-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90061", "01/01/2026", "12/31/2026"))
    for n in (1, 2):
        write(tmp_path, f"{base}-A{n}", _amend(f"{base}-A{n}", "JVM-HO-90061", base, "10/28/2026"))
    loaded = PolicyCatalog.load(tmp_path)
    before = loaded.resolve("JVM-HO-90061", date(2026, 10, 27))
    assert isinstance(before, Resolved) and before.document.doc_id == base
    on = loaded.resolve("JVM-HO-90061", date(2026, 10, 28))
    assert isinstance(on, Ambiguous)
    assert set(on.candidates) == {base, f"{base}-A1", f"{base}-A2"}
    after = loaded.resolve("JVM-HO-90061", date(2026, 10, 29))
    assert isinstance(after, Ambiguous)
    assert set(after.candidates) == {f"{base}-A1", f"{base}-A2"}


WIND_ENDORSEMENT = (
    "- **JV-HO 312 (01/24) Windstorm or Hail Deductible:** Loss caused by windstorm or hail is "
    "subject to the windstorm or hail deductible shown, in place of the all-perils deductible.\n"
)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda t: t.replace(WIND_ENDORSEMENT, ""), "no attached provision"),
        (
            lambda t: t.replace("**JV-HO 312 (01/24) Windstorm", "**JV-HO 312 (07/19) Windstorm"),
            "same code and edition",
        ),
        (
            lambda t: t.replace(
                "- JV-HO 54 (01/24) Earthquake\n", "- JV-HO 54 (07/19) Earthquake\n"
            ),
            "same code and edition",
        ),
        (
            lambda t: t.replace(
                "| Policy form | JV-HO 3 (07/19)", "| Policy form | JV-HO 3 (01/24)"
            ),
            "policy form",
        ),
    ],
    ids=["wording-removed", "attached-edition", "declared-edition", "policy-form-edition"],
)
def test_r3_declared_and_attached_endorsements_must_match(mutate, message):
    """Re-review R3, on JVM-DOC-HO-30682-2023."""
    doc_id = "JVM-DOC-HO-30682-2023"
    text = mutate(_source(doc_id))
    assert text != _source(doc_id)
    with pytest.raises(PolicyDocumentError, match=message):
        parse_document(text, source_name=f"{doc_id}.md")


def test_r3_base_forms_and_state_amendatory_sections_need_no_attached_provision(catalog):
    document = catalog.documents["JVM-DOC-HO-30682-2023"]
    assert "JV-HO 3" in document.form_codes and "JV-HO WA AM" in document.form_codes
    attached = {
        p.body.split(" (", 1)[0]
        for p in document.passages
        if p.kind == "endorsement" and p.heading_path[-1] == "Endorsements attached"
    }
    assert "JV-HO 3" not in attached and "JV-HO WA AM" not in attached
    assert any(p.heading_path[-1] == "Washington amendatory endorsement" for p in document.passages)


def _drop(line: str):
    return lambda text: text.replace(line, "")


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (_drop("- **Document type:** Declarations and policy wording\n"), "document type"),
        (
            lambda t: t.replace(
                "**Declarations issued:** 01/01/2026", "**Declarations issued:** soon"
            ),
            "issued date",
        ),
        (
            lambda t: t.replace(
                "- **Declarations issued:**",
                "- **Document type:** Other\n- **Declarations issued:**",
            ),
            "more than once",
        ),
        (
            lambda t: t.replace("# Juniper Vale Mutual - Homeowners policy", "Juniper Vale Mutual"),
            "title",
        ),
        (
            lambda t: t.replace(
                "- JV-HO 3 (01/24) Homeowners Special Form", "- Homeowners Special Form"
            ),
            "unrecognised form",
        ),
        (
            lambda t: t + "\n### Endorsements attached\n\n- **JV-HO 99 (01/24) Other:** Text.\n",
            "not declared",
        ),
        (lambda t: t.replace("01/01/2026 to", "13/01/2026 to"), "valid calendar date"),
    ],
    ids=[
        "no-type",
        "bad-issued",
        "duplicate-field",
        "no-title",
        "bad-form",
        "undeclared",
        "bad-date",
    ],
)
def test_invalid_metadata_is_rejected_with_a_fixed_message(mutate, message):
    text = mutate(synthetic("JVM-DOC-HO-90046-2026", "JVM-HO-90046", "01/01/2026", "12/31/2026"))
    with pytest.raises(PolicyDocumentError, match=message) as raised:
        parse_document(text, source_name="JVM-DOC-HO-90046-2026.md")
    assert "Test Person" not in str(raised.value) and "13/01" not in str(raised.value)


def test_an_amended_id_and_a_replaces_field_must_agree():
    amended = synthetic(
        "JVM-DOC-HO-90047-2026-A1", "JVM-HO-90047", "01/01/2026", "12/31/2026"
    )  # -A1 id with no Replaces: must not become a base document
    with pytest.raises(PolicyDocumentError, match="amended version"):
        parse_document(amended)
    base = synthetic(
        "JVM-DOC-HO-90047-2026",
        "JVM-HO-90047",
        "01/01/2026",
        "12/31/2026",
        replaces="JVM-DOC-HO-90047-2025",
        effective="03/01/2026",
    )
    with pytest.raises(PolicyDocumentError, match="amended version"):
        parse_document(base)


def test_every_predecessor_is_listed_on_an_amendment_effective_date(tmp_path):
    base = "JVM-DOC-HO-90048-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90048", "01/01/2026", "12/31/2026"))
    for doc_id, replaces, effective in (
        (f"{base}-A1", base, "03/01/2026"),
        (f"{base}-A2", base, "03/01/2026"),
        (f"{base}-A3", f"{base}-A1", "06/01/2026"),
    ):
        write(tmp_path, doc_id, _amend(doc_id, "JVM-HO-90048", replaces, effective))
    result = PolicyCatalog.load(tmp_path).resolve("JVM-HO-90048", date(2026, 6, 1))
    assert isinstance(result, Ambiguous)
    assert set(result.candidates) == {f"{base}-A1", f"{base}-A2", f"{base}-A3"}


def test_the_clean_corpus_passes_every_identity_and_chain_check(catalog):
    assert catalog.flags == [] and catalog.invalid_policies == {}
    for document in catalog.documents.values():
        assert document.policy_number == policy_number_for(document.doc_id)


def test_a_loss_before_a_2027_amendment_gets_the_earlier_version(catalog):
    amendments = [
        d
        for d in catalog.documents.values()
        if d.replaces and d.effective_date and d.effective_date.year == 2027
    ]
    assert len(amendments) == 3
    for amendment in amendments:
        day = amendment.effective_date - timedelta(days=1)
        result = catalog.resolve(amendment.policy_number, day)
        assert isinstance(result, Resolved)
        assert result.document.doc_id == amendment.replaces
        assert not result.boundary


def test_a_policy_with_no_document_is_never_guessed(catalog):
    result = catalog.resolve("JVM-HO-22118", date(2026, 6, 1))
    assert isinstance(result, NoDocument)


# AC7: isolation


@pytest.mark.parametrize(
    "resolution",
    [
        NoDocument("JVM-HO-22118", date(2026, 6, 1)),
        Ambiguous("JVM-HO-20481", date(2026, 10, 28), ("a", "b"), "test"),
        "JVM-DOC-HO-20481-2026",
    ],
)
def test_passages_need_a_resolved_document(resolution):
    with pytest.raises(TypeError):
        passages_for(resolution)


@pytest.mark.parametrize("claim", CLAIMS, ids=[c["claim_number"] for c in CLAIMS])
def test_only_the_resolved_documents_passages_are_returned(catalog, claim):
    result = catalog.resolve(claim["policy"], date.fromisoformat(claim["incident_date"]))
    passages = passages_for(result)
    assert passages
    assert {p.doc_id for p in passages} == {result.document.doc_id}


# AC8: missing-documents report


def test_report_lists_missing_and_invalid_policies_without_private_details(catalog):
    terms = read_polaris_terms(FIXTURES_DIR / "polaris")
    report = build_report(catalog, CLAIMS, terms, date(2026, 12, 14))
    assert "JVM-HO-22118" in report
    assert "Invalid term date in extract (13012026 to 12312026)" in report
    for claim in CLAIMS:
        assert claim["claim_number"] in report
    assert "Of 182 policies in the sample:" in report
    assert "- No document covering the as-of date: 102" in report
    for _, holder, address, *_ in POLICIES:
        assert holder not in report and address not in report
    assert "HOLLOWAY" not in report and "AS400" not in report


def _report_section(report: str, title: str) -> str:
    return report.split(f"### {title}", 1)[1].split("\n## ", 1)[0].split("\n### ", 1)[0]


def test_report_separates_missing_ambiguous_and_invalid_policies(tmp_path, catalog):
    # 10/28/2026 is the JVM-HO-20481 A1 effective date: ambiguous, not missing.
    report = build_report(catalog, [], [], date(2026, 10, 28))
    assert "JVM-HO-20481" in _report_section(report, "Ambiguous version on the as-of date")
    assert "JVM-HO-20481" not in _report_section(report, "No document covering the as-of date")
    assert "JVM-HO-22118" not in report  # no document at all, so not in the sample

    folder = tmp_path / "docs"
    shutil.copytree(DOCS, folder)
    write(
        folder,
        "JVM-DOC-HO-90030-2026",
        synthetic("JVM-DOC-HO-90030-2026", "JVM-HO-90030", "01/01/2026", "12/31/2026").replace(
            "- **Document type:** Declarations and policy wording\n", ""
        ),
    )
    report = build_report(PolicyCatalog.load(folder), [], [], date(2026, 10, 28))
    assert "JVM-HO-90030" in _report_section(report, "A document failed validation")
    assert "- A document failed validation: 1" in report


def test_report_never_quotes_text_from_a_malformed_document(tmp_path):
    base = "JVM-DOC-HO-90031-2026"
    write(tmp_path, base, synthetic(base, "JVM-HO-90031", "01/01/2026", "12/31/2026"))
    amendment = synthetic(
        f"{base}-A1",
        "JVM-HO-90031",
        "01/01/2026",
        "12/31/2026",
        replaces="Test Person 1 Test Road AS400-123",
        effective="03/01/2026",
    )
    write(tmp_path, f"{base}-A1", amendment)
    (tmp_path / "Test Person statement.md").write_text("Test Person, 1 Test Road", encoding="utf-8")
    loaded = PolicyCatalog.load(tmp_path)
    report = build_report(loaded, [], [], date(2026, 6, 1))
    assert {f.code for f in loaded.flags} == {"invalid_document"}
    for private in ("Test Person", "Test Road", "AS400"):
        assert private not in report
    assert "A file with a non-standard name" in report
    assert isinstance(loaded.resolve("JVM-HO-90031", date(2026, 6, 1)), Ambiguous)


def test_committed_report_matches_a_fresh_run(catalog):
    committed = Path(__file__).resolve().parents[1] / "docs" / "week-02" / "missing-documents.md"
    terms = read_polaris_terms(FIXTURES_DIR / "polaris")
    fresh = build_report(catalog, CLAIMS, terms, date(2026, 12, 14))
    assert committed.read_text(encoding="utf-8") == fresh
    assert fresh.isascii()
