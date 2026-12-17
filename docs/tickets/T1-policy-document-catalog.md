# T1 Policy document catalog, effective-document resolver and document view

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 4-6h |
| Depends on | Client approval of the Week 2 tickets |
| Blocks | T2, T3, T4 (claim-based cases) |
| Status | Done (merged to `dev`, #16) |
| Client approval | Version 2 approved 2026-12-16 by email with the full set; version 1 approved 2026-12-15 by email |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.1, 3.2 and 3.6. Requirements: W2-CR2, W2-CR5, W2-CR6, W2-CR7, W2-CR14.

## User stories

- As an adjuster, I can see which policy document version was used for my claim and why, so I can trust that the wording applies to the date of loss.
- As an adjuster, when no policy document is found for my claim, I am told so plainly, and nothing is guessed.
- As an adjuster, every citation opens the exact document and passage, highlighted.

## Scope

In:
- Load and validate every document in `fixtures/policy_documents/` (215 today, the confirmed scope, W2-CR14): header fields, "replaces" links, effective dates, policy period, form and endorsement codes.
- Structure-first, clause-level chunking into passages with `passage_id`, `source_text`, `retrieval_text`, `source_location` and related-passage links.
- The effective-document resolver, with a selection reason, "no document found" and "ambiguous".
- The missing-documents report.
- A read-only document view with passage anchors and server-side checks.

Out:
- Embeddings, ranking and the results panel (T2, T3).
- Any change to the claim coverage record, the policy page or the Claim Brief.

## Acceptance criteria

1. **Catalog.**
   - Every document in the folder loads (215 today). No document count or file list is hard-coded.
   - **Repeatable for additions (W2-CR14):** a test adds a synthetic document to a temporary copy of the folder and reloads. The new document is catalogued and chunked, and the resolver and the missing-documents report reflect it. The `passage_id` values of unchanged documents stay the same.
   - The catalog flags, rather than resolves, each of these:
     - a "replaces" link to a missing document;
     - two versions of a policy with the same effective date;
     - overlapping terms.
   - Each check has a test with a synthetic document.
2. **Chunking.**
   - Each declarations row, coverage item, exclusion, condition and endorsement provision is one passage.
   - Each exclusion passage's `retrieval_text` and `source_text` include the section lead-in.
   - No passage spans two structural units, and the body text of a unit never appears in two passages. Only shared context needed to keep the meaning (the heading path and a section lead-in such as "We do not insure loss caused by:") may repeat across passages.
   - 800 characters is an upper limit only. A longer unit is split at sentence boundaries with numbered sub-ids.
   - Tests cover each rule. The passage count and the longest passage are recorded in the T5 findings.
3. **Stable ids.**
   - `passage_id` has the form `<section>-<n>` (for example `exclusions-2`), is unique within its document and uses only URL-path-safe characters (lowercase letters, digits, hyphens). A passage is identified globally by (`doc_id`, `passage_id`).
   - It is identical across two loads of the same file, which a test proves.
4. **Related passages.** Each declarations deductible or coverage line is linked to the endorsement or provision that modifies it. A test proves this on JVM-HO-36699 (JV-HO 312 wind/hail deductible).
5. **Resolver.** It returns exactly one of these, and never the nearest or latest document:
   - the document with a selection reason naming the term, the version's effective date and any later version that does not apply yet;
   - "No policy document found for this policy and date of loss";
   - "Ambiguous version, manual review" with the candidates.
6. **Resolver tests.** All 5 seeded claims resolve to their expected document; JVM-CL-260014 resolves to the base document, not the A1 amendment. The boundary and edge cases below each have a test with this expected state (W2-A3; pending confirmation by the policy library manager):

   | Case | Expected state |
   |---|---|
   | JVM-HO-20481, 10/27/2026 (day before the A1 effective date) | `JVM-DOC-HO-20481-2026`, no flag |
   | JVM-HO-20481, 10/28/2026 (A1 effective date; the change happens at 12:01 a.m.) | Ambiguous version, manual review; both candidates listed |
   | JVM-HO-20481, 10/29/2026 (day after) | `JVM-DOC-HO-20481-2026-A1`, no flag |
   | A term's last day, when no other document covers that day | That term's document, with a boundary flag |
   | A day covered by two terms (a renewal starting on the prior term's end date, or overlapping terms) | Ambiguous version, manual review |
   | A date between terms | No policy document found |
   | Two versions with the same effective date | Ambiguous version, manual review |
   | A date in a term whose version chain has a missing "replaces" target | Ambiguous version, manual review; the chain is flagged in the catalog |
   | A loss before a 2027-dated amendment's effective date | The earlier version, no flag |
   | `JVM-HO-22118` | No policy document found (none in the available sample) |
7. **Isolation.** Passage lookup accepts only a resolved document. A test shows no passage from another policy or version can be returned for any seeded claim.
8. **Missing-documents report.**
   - A command writes a report listing every seeded claim and Polaris extract policy with no document for the relevant date, plus the sample policies with no document covering a given date.
   - The report is generated, not hand-written.
   - A test checks it lists `JVM-HO-22118`.
9. **Document view.**
   - `/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}` renders the document with each passage anchored and the target passage highlighted. The page scrolls to it through the fragment `#p-<passage_id>`, which the server never relies on, because browsers do not send it.
   - The header shows the document id and the selection reason.
   - On a claim whose frozen coverage has a "not migrated" sentinel, document amounts carry the label "From the policy document, not the claim's recorded coverage (Not migrated)" (W2-CR7).
     Implementation note (2026-12-17, T3 review P07): the label is applied line by line, as in T3 AC4: a declarations row whose own line in the frozen coverage is "Not migrated" carries it; every other amount carries "From the policy document".
10. **Server-side checks**, each with a test:
    - `view_claim` and `view_policy` are both required (403 without either);
    - the claim must exist (404);
    - the document must be the claim's effective document (404 otherwise, including another policy's document or the A1 version for JVM-CL-260014);
    - the passage id in the path must exist in that document (404 for an unknown passage id and for a passage id that exists only in another document);
    - files are read only from the approved document folder, and a path-traversal attempt returns 404.
11. **Week 1 unchanged.** The existing test suite passes without modification. The policy page and the Claim Brief render as before.

## Technical references

- Documents: [fixtures/policy_documents/README.md](../../fixtures/policy_documents/README.md).
- Frozen coverage and the not-migrated sentinel: [ADR 0003](../adr/0003-polaris-policy-mirror.md); use `coverage_view()` in `app/legacy/coverage.py`.
- Permissions: [app/domain.py](../../app/domain.py), [docs/roles-and-security.md](../roles-and-security.md). Enforce on the server.
- Routes and templates: [app/routes/web.py](../../app/routes/web.py), [app/templates/claim_detail.html](../../app/templates/claim_detail.html).
- New modules (proposed): `app/modernization/policy_documents.py` (catalog, chunking, resolver), a new template for the document view, `tests/test_policy_documents.py`, `tests/test_policy_document_view.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. No model call and no network access in this ticket.
