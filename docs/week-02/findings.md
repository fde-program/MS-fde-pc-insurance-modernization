# Week 2 data findings: policy wording for a claim (T5)

Status: complete for delivery on 2026-12-18. Ticket: [T5](../tickets/T5-spec-findings-adr.md). Spec: [Week 2 spec](spec.md). Decision record: [ADR 0007](../adr/0007-policy-wording-retrieval.md). Search quality and every miss: [evaluation](evaluation.md).

Every figure is labelled **measured** (counted from the repository, the catalog or the live records) or **estimated** (calculated, not observed). Nothing in this document changes an evaluated result.

## 1. Findings D1 to D10

| ID | Finding | Measured outcome after the build |
|---|---|---|
| D1 | The three inherited contractor cases search claim evidence, not policy documents. No test reads `rag_cases.json` | Rerun against the current evidence retriever: 3 of 3 pass; rag-001 passes only on a tie broken by evidence number (evaluation section 4). They do not measure policy-wording search |
| D2 | Two homeowners form editions (JV-HO 3 07/19 in 13 documents, 01/24 in 151) differ in material clauses; state endorsements differ too. The document must be chosen by rule, not similarity | Resolver chooses by date of loss (ADR 0007, decision 3). 0 wrong-version results in both evaluation splits |
| D3 | 11 amended declarations replace earlier versions mid-term. For JVM-CL-260014 the latest version gives the wrong Coverage A limit | JVM-CL-260014 resolves to `JVM-DOC-HO-20481-2026`, the version in force on its date of loss; version and boundary cases pc-022 to pc-027 correct |
| D4 | `JVM-DOC-HO-19307-2025` declares the dwelling limit and deductible that JVM-CL-250902's frozen coverage records as not migrated (W2-CR7). The same document also serves JVM-CL-260016 | Document amounts shown only as labelled, cited quotes; the coverage record still says "Not migrated" (evaluation criterion 6) |
| D5 | Declarations pages carry the named insured and address. Free-text questions can carry personal details and case references | Identity-only declarations rows are never sent and never ranked. 0 known private values in the 560 captured embedding payloads (evaluation 5.1) A question-privacy gap for known names in other orders was found and fixed after the evaluation (C01; evaluation section 11) |
| D6 | Optional endorsements change answers; JV-HO 312 replaces the all-perils deductible for wind and hail | Related-clause expansion adds the endorsement and the declarations line, independently of K (T2 AC10, tested) |
| D7 | The 5 seeded claims sit on 4 distinct policies | Unchanged. All 5 resolve to a document (section 3) |
| D8 | Three amendments are dated 2027 | Resolved by the same date rule; no special case |
| D9 | `JVM-HO-22118` is in Polaris but has no document in the indexed sample. 102 of 182 sampled policies have no document covering 2026-12-14 | Confirmed by the generated report (section 3). The extract also records an invalid term date for `JVM-HO-22118`. Cause open with the policy library manager |
| D10 | Only "collision" and hail appear in the sample among the claims adjuster contact's terms. Glass breakage, a vehicle total loss and wind-driven debris appear in no sample document; such questions must return "No matching passage" | **Not met.** 0 of 5 questions the policy does not answer got "No matching passage"; passages were shown with the fixed notice (evaluation 3.4). Decision open with the coverage review lead |

## 2. Measured figures

### Catalog and passages (T1)

Measured offline from the catalog of `fixtures/policy_documents/` (corpus SHA-256 `175b2e00...`, the hash frozen in the retrieval configuration). The passage count matches the live ingestion records.

| Figure | Value | Label |
|---|---|---|
| Documents | 215 | Measured |
| Policies with at least one document | 182 (149 with one document, 33 with two) | Measured |
| Passages | 8,006 (mean 37.2 per document) | Measured |
| Passages eligible for embedding / kept local | 6,453 / 1,553 | Measured |
| Longest passage (`source_text`) | 394 characters (`conditions-3`, the same clause in 151 documents) | Measured |
| Longest search text (`retrieval_text`, with heading path) | 433 characters | Measured |
| Units split at the 800-character limit | 0 | Measured |
| Mean passage length | 102 characters | Measured |

The spec estimated 4,000 to 6,000 passages; the measured count is higher because declarations rows and list items are separate passages.

### Ingestion (T2)

Measured from the three live records and the call journal in `.local/policy-ingest/` (runs `20261217T060124Z`, `20261217T171008Z`, `20261217T172740Z`; records kept unedited). Per-run figures are in [T2](../tickets/T2-hybrid-retrieval-and-answerability.md#live-evidence-ac12).

| Figure | Value | Label |
|---|---|---|
| Unique corpus texts embedded (after deduplication) | 519, from 6,453 eligible passages (92% fewer calls) | Measured |
| Unique evaluation-question texts embedded | 41, for 42 cases (pc-024 and pc-025 share one text) | Measured |
| Successful embedding calls | 560 (519 corpus + 41 question): one per unique text | Measured |
| Throttled attempts (HTTP 429), each retried with back-off | 229 (220 corpus, 9 question); not counted as calls | Measured |
| Total attempts in the journal | 789 = 560 successful + 229 throttled; no other failure | Measured |
| Input tokens | 11,515 (10,642 corpus, 873 question) | Measured |
| Duration | 1,505.7 s over 3 runs (1,173.2 + 321.4 + 11.1), throttling and back-off included | Measured |
| Query-embedding latency | median 418.1 ms, slowest 593.1 ms, over the 41 successful question calls; throttled attempts excluded | Measured |
| Cost | USD 0.000230 (from measured tokens and the price per 1,000 tokens given to the command) | Estimated |
| Vectors in the cache | 560 of 560; 215 of 215 documents complete | Measured |

The spec estimated about 250,000 input tokens and under USD 0.01; deduplication and short passages made the measured tokens about 5% of that.

Deadline: runs 2 and 3 used a rotated key after the 12:05 PM expiry on 2026-12-17. This is a recorded deviation (evaluation section 10, M04), open in section 5.

## 3. Missing-documents report

The committed report is generated, not written by hand: [missing-documents.md](missing-documents.md) (`uv run python -m scripts.policy_missing_documents --as-of 2026-12-14`). Summary, as measured:

- All 5 seeded claims have a document for their date of loss.
- Of the Polaris extract rows, every policy has a document for its term except `JVM-HO-22118`, whose extract records an invalid term date (`13012026`) and which has no document in the sample.
- Of the 182 sampled policies, 102 have no document covering 2026-12-14, 0 are ambiguous on that date and 0 documents failed validation.

A claim on a policy with no document shows "No policy document found for this policy and date of loss" and no question box; nothing is guessed (W2-CR6; evaluation criterion 7).

## 4. Client assumption checks

| Assumption | Evidence | Result |
|---|---|---|
| The previous contractor's test questions pass, so the work is mostly done | The three cases in `training/evaluation/rag_cases.json` search claim evidence records, not policy documents; no test read them. Rerun: 3 of 3 pass, one only on a tie (D1) | The cases pass but do not test policy-wording search. 42 new cases were written for it (evaluation) |
| Every policy lives in Polaris, so everything is searchable | The Polaris extracts hold structured policy records (term, coverage lines), not policy wording. Wording comes from a separate document store, sampled in `fixtures/policy_documents/`. 102 of 182 sampled policies have no current document; `JVM-HO-22118` is in Polaris with no document (D9) | Polaris records alone do not make wording searchable; document coverage of the sample is incomplete, cause not yet known |

## 5. Open questions

| # | Question | Owner | Status |
|---|---|---|---|
| 1 | Why do 102 sampled policies have no document covering today, and why does `JVM-HO-22118` have none? | Policy library manager | Asked 2026-12-14; open, the team is checking |
| 2 | Is the boundary-day rule (W2-A3) acceptable, and does the selection reason show enough? The policy library manager asked us to choose for endorsements; we show base provision and endorsement linked and labelled (W2-A4) | Policy library manager | Open; no answer recorded |
| 3a | Review of the caller-language questions. Five representative questions, one per pattern, were sent by email on 2026-12-17: collision (pc-004), hail with a separate hail deductible (pc-011), cracked windshield (pc-032), total loss (pc-033), wind-blown debris with no damage described (pc-034). The remaining eight vocabulary-gap questions (pc-002, pc-007, pc-001, pc-010, pc-012, pc-003, pc-017, pc-013) were sent verbatim by email on 2026-12-17, so all nine T4 AC4 items have been submitted for review; feedback on the eight is pending | Claims adjuster contact | Submission for review: met (all nine items and the five patterns). Feedback: partially received. The five pattern questions were reviewed: they mostly sound realistic; the contact suggested splitting the skylight question from the deductible question (pc-011) and simplifying some caller wording. The frozen dataset is not changed; reworded or split questions would form a new held-out set. Eight pending. Expected "No matching passage" results: unmet (item 6). T4 AC4 stays partly met |
| 3b | Real caller examples with no policyholder details | Claims adjuster contact | Offered; none received |
| 3c | How long can a result take during a call? | Claims adjuster contact | Answered: A few seconds at most during a call, with a visible loading indicator for slower responses. Measured parts are within it (offline retrieval at most 53.2 ms; live query embedding median 418.1 ms, slowest 593.1 ms), but the end-to-end wait, including throttling and a cold start, is not measured. The loading indicator is a new request, not built; it is a handoff item |
| 4 | When a question could refer to several provisions: a clarifying question or a short list? The panel shows a short list, as the tickets proposed | Coverage review lead | Open; no answer recorded |
| 5 | Will a gateway key be available for the Monday demo? Without one, prepared demonstration questions use stored vectors and any other question gets keyword results with a notice | Program | Open |
| 6 | Accept "passages with the fixed notice" for questions the policy does not answer (D10), or hold the release for a separately evaluated answerability step? | Coverage review lead | Open (evaluation 3.4, M01) |
| 7 | Are the evaluation-question embeddings made after the key deadline, with the rotated key, acceptable? | Program and coverage review lead | Recorded deviation (evaluation section 10, M04); open |

## 6. Corpus scope and adding documents

Confirmed scope (W2-CR14, coverage review lead, 2026-12-15): the 215 documents covering 182 policies in `fixtures/policy_documents/`, a sample of a library of about 120,000 active policies, mostly homeowners.

Adding documents later means rerunning the T2 ingestion command, with no code change and no document count in code ([operations](../operations.md#policy-passage-embeddings-week-2-t2)):

1. copy the documents into the folder;
2. `uv run python -m scripts.policy_ingest` (dry run: counts, payload files, leak check; no call);
3. `uv run python -m scripts.policy_ingest --live` (manual, by a person with the gateway key): embeds only uncached texts;
4. regenerate [missing-documents.md](missing-documents.md) with the T1 command;
5. restart the app.

New documents are not covered by the evaluation; their search quality is unmeasured until cases are written for them.

## 7. Future scalability (estimates only; nothing built)

Every figure below is an **estimate** scaled from the sample. No infrastructure is added this week.

**Assumption about document versions:** the library holds, per active policy, the same number of document versions as the sample: 215 documents for 182 policies, about 1.18 per policy (the current term plus an occasional amended declarations), with about 37 passages per document. Prior terms kept for older claims are not included; each retained prior term would add about one more document per policy and scale the figures accordingly.

| Figure | Estimate | How |
|---|---|---|
| Documents | about 142,000 | 120,000 x 1.18 |
| Passages | about 5.3 million | 142,000 x 37.2 |
| Passages eligible for embedding | about 4.3 million | 80.6% eligible, as in the sample |
| Vector storage, before deduplication | about 8.7 GB | 4.3 million x 512 float32 (2,048 bytes) |
| Unique texts after deduplication | unknown | The sample's 92% saving comes from shared form wording; declarations rows vary per policy, so the saving at library scale cannot be estimated from 182 policies |
| Input tokens, before deduplication | about 87 million | 4.3 million x 20.5 tokens (the sample's mean per unique corpus text) |
| Embedding cost, before deduplication | about USD 1.75 | At the same price per 1,000 tokens as the sample estimate |
| Duration, before deduplication | weeks to months | At the sample's observed 0.26 to 0.8 successful calls per second through the gateway; throttling, not cost, limits a full load |

What would change, as already listed in the spec (section 4): vectors stored and loaded per document from a keyed store; incremental ingestion by content hash from a document-store feed; BM25 term statistics computed across the library; text extraction or OCR for PDF and scanned documents; cache-version monitoring and a re-embedding plan when the model changes. Retrieval stays per document, so per-claim search needs no approximate index.
