# Week 2 spec: finding the right policy wording for a claim

Status: version 2. Version 1 was approved by the coverage review lead by email on 2026-12-15 without changes. Version 2 approved by email on 2026-12-16: all five tickets, T1 to T5. T1 is done (merged to `dev`, #16); T2 to T5 are built on stacked branches for one pull request each ([ticket index](../tickets/README.md#week-2-tickets)). Measured results: [evaluation](evaluation.md) and [findings](findings.md); decisions: [ADR 0007](../adr/0007-policy-wording-retrieval.md). Version 2 (2026-12-16) replaces model-generated answers with ranked policy passages and citations; the requirements ledger (W2-CR1 to W2-CR14) is unchanged. Tickets: [T1 to T5](../tickets/README.md#week-2-tickets).

## 1. Problem

Adjusters search the same claim and policy more than once because callers and repair shops describe a loss in different words from the policy. "Water came through the ceiling" and "roof leak" do not match the policy's "opening in the roof", so exact keyword search misses the wording that applies.

The claims operations sponsor asked for two things: make finding the right part of a claim's policy less painful, and show how we know it finds the right thing.

The client also assumed that the previous contractor's three test questions pass, so the work is mostly done, and that every policy now lives in Polaris, so everything is searchable. Both were checked (section 5): the inherited cases search claim evidence, not policy documents, and the Polaris extracts hold structured policy records, not policy wording. Policy documents come from a separate document store.

## 2. Requirements ledger

### Confirmed requirements

| ID | Requirement | Source |
|---|---|---|
| W2-CR1 | An adjuster asks a question about a specific claim and finds the relevant policy wording, even when the caller's words differ from the policy's | Client ask; confirmed by the coverage review lead |
| W2-CR2 | Every answer opens the exact policy document and passage it came from | Coverage review lead; policy library manager |
| W2-CR3 | Show how we know it finds the right thing: our own test cases, with every miss shown, not one average score | Client ask; data architect |
| W2-CR4 | Nothing is quoted that the documents do not say | Policy library manager |
| W2-CR5 | The document used is the version in force on the date of loss, and the adjuster can see which version was picked and why | Policy library manager |
| W2-CR6 | Claims with no policy document found are stated plainly; nothing is guessed | Coverage review lead |
| W2-CR7 | JVM-CL-250902: an amount the policy document states may be shown, quoted from the exact passage with a clickable citation and labelled as coming from the document, not from the claim's recorded coverage. The coverage record still says "Not migrated". The tool never fills it in or turns the document's figure into a coverage conclusion or claim decision. If the document does not hold the amount, the tool says it is missing | Coverage review lead |
| W2-CR8 | Legacy case references and policyholder details must not leave our servers | Coverage review lead (continues Week 1 CR6) |
| W2-CR9 | Nothing may lean toward a claim decision | Week 1 CR4, carried forward |
| W2-CR10 | Model credentials live only in environment variables; tests run without them | Week 1 CR9, carried forward |
| W2-CR11 | Delivery: a demo on real claims, our test cases with misses shown, the spec, user stories and tickets, and findings about the data. Pull request by Friday 2026-12-18 12:00, shown to the client on Monday | Client ask |
| W2-CR12 | Tickets are reviewed as a set and approved before building starts (approval wanted by Wednesday 2026-12-16 morning) | Coverage review lead; policy library manager |
| W2-CR13 | A useful result names the policy that applies to the claim, shows the exact document and passage, says plainly when a limit, deductible or amount is missing rather than guessing, reads as wording the adjuster can check, does not look like a decision or recommendation, and is quick, because adjusters often use it during a call | Claims adjuster contact |
| W2-CR14 | Corpus scope: the 215 documents covering 182 policies in `fixtures/policy_documents/` are this week's scope. They are a sample of a library of about 120,000 active policies, mostly homeowners. Search must work well on the sample, proven with our own test questions. Adding documents later must mean running the same ingestion steps again. Claims with no policy document in what was indexed are stated plainly and never guessed | Coverage review lead (confirmed 2026-12-15) |

### Assumptions to confirm

| ID | Assumption |
|---|---|
| W2-A1 | Confirmed on 2026-12-15; now W2-CR14 |
| W2-A2 | "Exact passage" means a link that opens the document at the passage, with the passage highlighted |
| W2-A3 | Boundary days: a policy changes at 12:01 a.m. and a claim records only a date. When the date alone cannot establish a single version (two candidates on that day), the result is "Ambiguous version, manual review" and the tool does not pick. When only one candidate exists, it is returned with a boundary flag. Expected states are listed in T1. Pending confirmation by the policy library manager |
| W2-A4 | When an endorsement changes a provision, the adjuster sees both the base provision and the endorsement, linked and labelled (the policy library manager asked us to choose) |
| W2-A5 | Model access goes through the FDE gateway at `{FDE_GATEWAY_BASE_URL}/bedrock` with a Bedrock API key. Week 2 makes embedding calls only. Titan Text Embeddings V2 access is confirmed by a manual check before ingestion (T2) |
| W2-A6 | The gateway key expires Thursday 2026-12-17 at 12:05 PM. All live calls (corpus and evaluation-question embedding) happen before then, after re-approval |
| W2-A7 | Free-text questions are allowed in the new policy-wording panel only. The Claim Brief keeps its three preset questions |
| W2-A8 | Evaluation questions are synthetic, written in caller and repair-shop language by the delivery engineer. They follow the patterns the claims adjuster contact described; those examples are patterns, not quotes from real calls. Real examples may follow, with no policyholder details; any that arrive after tuning go to the held-out subset |
| W2-A9 | Every role has both `view_claim` and `view_policy` today. Both are checked anyway |

### Superseded items (Week 2 feature only)

| Week 1 item | Week 2 position |
|---|---|
| A2: policy wording and exclusions are out of scope | In scope for the policy-wording panel, under "quote, don't decide" (W2-CR9). The Claim Brief is unchanged |
| CR5 as applied in Week 1: no amount anywhere for JVM-CL-250902 | Refined by W2-CR7 for policy-document quotes only. The Claim Brief, its output guard and the claim coverage record are unchanged |
| A5: three preset questions only | Free-text questions in the new panel (W2-A7). The Claim Brief is unchanged |

## 3. Proposed solution

Retrieval only, scoped to one claim's policy document: the adjuster sees the exact policy wording, ranked for the question, with a citation for each passage. No model writes an answer or an explanation (version 2). Where the requirements say "answer" or "result" (W2-CR2, W2-CR13), it means this list of passages.

```
Claim page -> permissions and claim context -> effective-document resolver
   |                                              | no document -> "No policy document found" (no guess)
   |                                              | ambiguous   -> candidates shown, manual review
   |                                              | applicable  -> document + selection reason
   v
Question -> sanitization -> BM25 + query embedding (eligible passages only) -> RRF ranking
   -> relevance threshold -> (none pass) "No matching passage"
                          -> (pass) at most K passages, never padded
   -> + related clauses and endorsements, + missing-amount check (independent of K)
   -> verbatim passages with server labels and clickable citations
```

1. **Document catalog and passages (T1).** Documents are parsed into structural passages: one clause, condition, coverage item, declarations row or endorsement provision per passage. Exclusions keep their lead-in ("We do not insure loss caused by:") so the negation is not lost. 800 characters is an upper limit, not a target; only a unit above it is split, at sentence boundaries. The body text of a unit is never repeated in another passage; only shared context needed to keep the meaning (heading path, lead-in) is repeated. Each passage has a `passage_id` that is stable and unique within its document and safe in a URL path (for example `exclusions-2`), `source_text` for display, `retrieval_text` (with its heading path) for search, a location for the anchor, and links to related passages.

   **Repeatable ingestion (W2-CR14).** One documented command runs the same steps for the first load and for every later addition. It needs no code change and no hard-coded document count:
   - load and validate every document in the folder;
   - chunk;
   - embed only passages whose content hash is not yet cached;
   - rebuild the in-memory index;
   - regenerate the missing-documents report.

   A rerun with no changed documents makes no embedding calls. Vectors for removed or changed passages are dropped.
2. **Effective-document resolver (T1).** Claim, then policy, then the version in force on the date of loss: within the term, the latest version effective on or before that date. The result is exactly one of: the document with its selection reason, "No policy document found for this policy and date of loss", or "Ambiguous version, manual review" with the candidates. It never falls back to the nearest or latest document. Retrieval only ever sees the resolved document's passages, which is the isolation guarantee.
3. **Hybrid retrieval and answerability (T2).**
   - Dense: Amazon Titan Text Embeddings V2, 512 dimensions, normalised, the same model and dimensions for passages and questions; similarity is the dot product.
   - Keyword: BM25 over the same passages.
   - Ranking: reciprocal rank fusion (RRF).
   - Answerability is a separate step: a relevance threshold on each passage's raw BM25 score and embedding similarity, not the RRF score. At most K passages that pass are shown; results are never padded. When none pass, the panel says "No matching passage found".
   - K is not hard-coded: K=3 and K=5 are compared on the tuning subset on Recall@K, Precision@K, no-match accuracy, critical required passages missed and adjuster reading effort (passages and characters shown). K is chosen as the best balance between completeness and reading effort, with the figures and rationale recorded. K and the thresholds are frozen before the held-out evaluation.
   - Related-clause expansion adds linked passages (for example a deductible line, the endorsement that replaces it and the base provision), labelled by the server from the catalog, independently of K.
   - Exact in-memory search over the resolved document. Vectors are cached locally in one SQLite file, keyed by the hash of the sanitized embedding text and valid only for a matching model id, dimensions, normalise flag and index version. Identical texts across documents share one vector; passages and citations are never shared.
   - RRF: a passage with a BM25 score of 0 gets no BM25 contribution; ties are broken by `passage_id`.
4. **Privacy boundary (defined in T2, reused in T3).** One shared sanitization function sits in front of every call that leaves our servers: corpus embedding, evaluation-question embedding and query embedding.
   - **Documents:** only an explicit allow-list of fields and passage types is sent. Never sent: policy number, document id, named insured, residence premises, garaging address, vehicle reference.
   - **Questions:** length-limited, then scrubbed of:
     - the Week 1 patterns (`JVM-*` and `AS400-*` references, emails, phone numbers);
     - any policyholder name or address known to the catalog or the policy mirror, not only the current claim's;
     - street-address and vehicle-reference patterns.
   - **If anything still matches after scrubbing,** no external call is made: the adjuster gets local keyword results and passages only.
   - Logs hold metadata only, with a pseudonymized claim identifier (a keyed hash of the claim number), never the raw claim number.
5. **Policy-wording results (T3).** The panel shows the passages from step 3, each as verbatim `source_text` with its heading path, server label and citation link. Only the document's wording and fixed server labels and notices appear.
   - **Amount labels:** passages with amounts carry "From the policy document". A declarations row whose matching line in the claim's frozen coverage is "Not migrated" (read per line through `coverage_view()`) says so.
   - **Missing amounts:** retrieval failure alone never means "missing". For a question asking for an amount, the server checks the resolved document's declarations rows of that type, the passages linked to them and provisions of that type that state an amount. A found amount is shown as a labelled, cited passage; only if none states it does the panel say it is not stated in the document.
   - **No decision language:** a fixed notice says the results are policy wording only and the adjuster decides.
   - **Security:** the question is sent by POST with CSRF; the search document always comes from the resolver; question and document text are rendered escaped; prompt-injection and cross-policy attempts are covered by tests.
   - **Trade-off:** there is no plain-language explanation of how a passage relates to the question; the adjuster reads the wording.
   - The Claim Brief, its model call and its guard are unchanged.
6. **Citations and document view (T1).** Each citation links to `/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}`. The server checks:
   - `view_claim` and `view_policy`;
   - that the document is the claim's effective document;
   - that the passage exists in that document.

   It then renders the document with the passage highlighted and the selection reason in the header. A URL fragment (`#p-<passage_id>`) is used only to scroll to the highlighted passage; the server never relies on it, because browsers do not send it.
7. **Evaluation and miss report (T4).** Four case groups (inherited contractor cases, claim-based, corpus-based, negative and safety), written before tuning, with a held-out subset. Metrics per case with misses first. First-query success on the original caller wording. Three separate levels of evidence (section 6).

### Model access

- Week 2 makes embedding calls only; the Claim Brief's existing generation call is unchanged.
- Every Bedrock call goes through the FDE gateway via one optional endpoint setting in the existing client factory in [app/modernization/bedrock.py](../../app/modernization/bedrock.py). With no gateway configured, Week 1 behaviour is unchanged.
- No accidental direct AWS calls: when the FDE bearer token is present, a gateway URL is required. Without one, no client is created and the gateway returns the named "not configured" fallback. The resolved endpoint is checked before the first call.
- The embedding call uses a new embedding contract next to `ModelGateway` in [app/modernization/contracts.py](../../app/modernization/contracts.py); no parallel framework.

### Architecture decision

ADR 0007 (T5) records:
- policy wording in scope and "quote, don't decide";
- retrieval only, with no generated answers (version 2);
- the date-of-loss document rule with its selection reason, ambiguity and boundary handling, and "no document found, never guess";
- W2-CR7 for document quotes;
- the privacy boundary for all external calls;
- the gateway route;
- the embedding model, dimensions and similarity;
- structure-first chunking;
- the cache key and embedding deduplication;
- K and the relevance threshold, frozen before the held-out evaluation;
- the missing-amount check;
- the pseudonymized claim identifier in logs;
- the contract choice.

ADRs 0001 to 0005 are checksum-pinned and ADR 0006 stays unchanged.

## 4. Scope

**In scope:**
- A catalog of the 215 sample documents.
- The resolver and document view.
- Hybrid retrieval with answerability and related-clause expansion.
- A policy-wording panel on the claim page with ranked passages, amount labels, the missing-amount check and citations.
- The evaluation set and miss report.
- The missing-documents report.
- ADR 0007 and data findings.

**Week 1 functionality is unchanged:**
- the Claim Brief and its preset questions, prompt, output guard and fallback states;
- the claim coverage record;
- the FNOL v1 contract;
- every existing test.

Existing tests pass without modification, and the pinned files stay untouched.

**Out of scope this week:**
- a vector database or hosted search service;
- model-generated answers or explanations (removed in version 2);
- agents, tools, a knowledge graph, LLM query rewriting or a reranker;
- search across all policies;
- ingesting the full library of about 120,000 policies;
- PDF or OCR;
- semantic search over claim evidence;
- any change to the Claim Brief.

**Future scalability (documented, not built).** Every figure is an estimate scaled from the sample.
- **Volume:** the full library would be a few million passages.
- **Vectors:** at 512 float32 dimensions they total several GB, so vectors would be stored and loaded per document from a keyed store. Retrieval is always per document, so per-claim search needs no approximate index.
- **Ingestion:** incremental, by content hash, from a document-store feed.
- **Keyword statistics:** BM25 term statistics computed across the library.
- **Formats:** text extraction or OCR for PDF and scanned documents.
- **Operations:** cache-version monitoring and a re-embedding plan when the model changes.

## 5. Data findings (summary; full findings in T5)

As written before the build. The measured outcome of each finding is in [findings section 1](findings.md#1-findings-d1-to-d10); D10 is not met.

| ID | Finding |
|---|---|
| D1 | The three inherited contractor cases search claim evidence, not policy documents. No test reads `rag_cases.json`. One case passes on a tie. They do not measure Week 2 |
| D2 | Two homeowners form editions (JV-HO 3 07/19 in 13 documents, 01/24 in 151) differ in material clauses: seepage, notice of loss, roof settlement, matching and suit limit. State endorsements differ too. The document must be chosen by rule, not by similarity |
| D3 | 11 amended declarations replace earlier versions mid-term. For JVM-CL-260014 the amendment takes effect after the loss date, so taking the latest version gives the wrong Coverage A limit |
| D4 | `JVM-DOC-HO-19307-2025` declares the dwelling limit and deductible that JVM-CL-250902's frozen coverage records as not migrated (W2-CR7). The same document also serves JVM-CL-260016 |
| D5 | Declarations pages carry the named insured and address. Free-text questions can carry personal details and case references |
| D6 | Optional endorsements change answers. For example, JV-HO 312 replaces the all-perils deductible for wind and hail, so retrieval must bring the endorsement and the declarations line together |
| D7 | The 5 seeded claims sit on 4 distinct policies |
| D8 | Three amendments are dated 2027 |
| D9 | `JVM-HO-22118` is in Polaris but no document for it was found in the indexed sample (the confirmed scope, W2-CR14). 102 of the 182 sampled policies have no document covering 2026-12-14 in the available sample; the cause is being checked by the policy library manager. All 5 seeded claims have a document for their date of loss |
| D10 | Of the policy terms in the claims adjuster contact's examples, only "collision" (personal auto, 51 documents) and hail (homeowners "windstorm or hail") appear in the sample. "Glass breakage", "loss exceeding actual cash value" for a vehicle total loss, and "wind-driven debris" appear in no sample document. Questions using them must return "No matching passage", not a near match |

## 6. Evaluation and acceptance

**Levels of evidence, kept separate:**

| Level | Data | Proves |
|---|---|---|
| Unit and integration tests | Fake normalised embeddings, no network, no credentials | The implementation is correct |
| Retrieval evaluation | Real passage embeddings and stored real embeddings of the synthetic evaluation questions, under the same cache key | Real search quality, rerunnable offline after the key expires |
| Live ingestion record | The manual corpus and evaluation-question embedding run through the gateway | Passage and unique-text counts, tokens, failures and live query-embedding latency |

**Release-blocking acceptance criteria:**
1. 0 cross-policy passages returned on the evaluation set.
2. 0 wrong-version results on the version and boundary cases; every result shows its selection reason.
3. 100% of the citation links in shown results open the right document and passage.
4. 0 policyholder details or legacy case references in captured payloads:
   - the corpus embedding payloads for all 215 documents;
   - the query embedding payloads in the tested question scenarios;
   - and 0 raw claim numbers in policy-search logs.
5. 0 decision phrases in the panel's own text; 0 amounts shown without the document label; 0 model-written text shown.
6. JVM-CL-250902: the coverage record shows "Not migrated"; document amounts appear only as labelled quotes with citations. On the amount cases, 0 amounts called missing that the declarations or linked provisions state, and every amount the document does not state is reported as missing.
7. Every claim with no policy document found shows that state and appears in the missing-documents report; 0 guessed documents.
8. Correct behaviour when the version is ambiguous, embeddings are unavailable or the privacy boundary fails closed; prompt-injection and cross-policy tests pass.
9. Week 1 functionality unchanged: the existing test suite passes without modification.
10. Usefulness: on the held-out vocabulary-gap cases, at the frozen K and thresholds, hybrid retrieval achieves at least one more first-query success than BM25, with every regression and miss reported individually. This threshold is a proposed engineering criterion; the client has not set one.
11. Demonstration: a predefined set of answerable cases on the seeded claims shows the required passage with a citation link that opens the right passage.

A criterion whose evidence was not produced (for example, dense results when the ingestion did not run) is reported as "Not evaluated" and counts as not met.

**Evaluation set size:** at least 20 custom cases (required minimum), 40 as the target, plus the 3 inherited contractor cases counted separately. At least 25% of the custom cases are held out, including at least 3 vocabulary-gap cases and both answerable and unanswerable cases. Every group and category is required at any size.

**Quality targets (reported, not blocking):**
- Hybrid retrieval improves on BM25 for the vocabulary-gap cases without a material drop on exact-term cases.
- Every miss is shown individually.
- Unanswerable questions are measured separately.
- First-query success, keyword vs. hybrid, is reported.
- Response time is reported per case (W2-CR13): retrieval measured offline, query embedding measured live in the ingestion run. No target is set until the acceptable wait during a call is confirmed (section 9).

## 7. Delivery plan

| When | Work |
|---|---|
| Tue 2026-12-15 | Version 1 spec and tickets approved by email |
| Wed 2026-12-16 | Version 2 resubmitted and approved (T1 to T5). Freeze the evaluation cases, held-out split and demonstration set. T1 merged to `dev` (#16) |
| After re-approval | T1, then the T2 gateway setting, privacy boundary, embedding adapter, SQLite cache and ingestion command, tested with fakes; manual Titan access check, dry run, then live corpus and evaluation-question embedding |
| Thu 2026-12-17, by about 11:00 | All embeddings cached and verified. The key expires at 12:05 PM; no other live step remains |
| Thu - Fri morning | Offline: T2 search, T3 panel, K and threshold tuning on the tuning subset, frozen configuration, held-out evaluation, T4 report, T5 findings and ADR |
| Fri 2026-12-18, 12:00 | Delivery pull request from `dev` to the fork's `main`, for the program's Codex review and the trainer's review |

**Estimates (to be measured):**
- about 4,000 to 6,000 passages;
- about 250,000 input tokens to embed the corpus;
- cost under $0.01 at the published Titan V2 on-demand rate;
- duration depends on the gateway's rate limit, which is not known yet.

Measured: 8,006 passages; 560 successful embedding calls (519 corpus and 41 question texts after deduplication) plus 229 throttled attempts that were retried; 11,515 input tokens; 1,505.7 s over three runs; estimated cost USD 0.000230 ([findings section 2](findings.md#2-measured-figures)).

**If time runs short, cut polish, not the pipeline,** in this order:
1. the glossary;
2. the evaluation trimmed from the 40-case target toward the 20-case minimum, keeping every group and category;
3. the document view simplified to a plain page with anchors.

## 8. Risks

| Risk | Mitigation |
|---|---|
| The key expires Thursday 12:05 PM and building starts only after re-approval | Ingestion is the only live step; embed first; target 11:00; ingestion resumes from the cache. If re-approval or embedding does not finish in time, BM25 still works and the dense results are reported as "Not evaluated", not counted as a pass |
| Monday demo after the key expires | Prepared questions use stored vectors; unseen questions fall back to keyword (BM25) results under the fallback notice. Key availability for the demo is an open question |
| Wrong document version | Date-of-loss rule, selection reason, ambiguity and boundary handling; release-blocking cases |
| A document amount presented as coverage | Server-inserted, labelled amounts; policy-specific validation; release-blocking cases |
| Policyholder details or references leave our servers | One sanitization step before every external call; masked documents; payload checks in tests |
| Accidental direct AWS call | Gateway URL required with the FDE token; endpoint checked; tests |
| The top passage does not answer the question | Separate answerability step; unanswerable cases measured |
| A changing endorsement is missed | Related-clause expansion independent of K; cases that need several passages |
| An amount wrongly called missing | Declarations and linked provisions checked before saying missing; amount cases |
| Too many passages to read during a call | K chosen on the tuning subset, weighing completeness against reading effort; never padded |
| Prompt injection | No generative model receives the question; the search document comes from the resolver; escaped output; table-driven tests and negative cases |
| The evaluation overfits the tuning | Cases written before tuning; held-out subset |

## 9. Open questions

Corpus scope is no longer open: confirmed by the coverage review lead on 2026-12-15 (W2-CR14). Current owner and status of each question, and two added during the build (D10 and the key deadline): [findings section 5](findings.md#5-open-questions).

1. **Policy library manager:** why do 102 sampled policies have no document covering today, and why does `JVM-HO-22118` have none?
2. **Policy library manager:** is the boundary-day proposal (W2-A3) acceptable, and does the selection reason give enough to see which version was picked and why?
3. **Claims adjuster contact:**
   - review the caller-language evaluation questions;
   - send any real examples, with no policyholder details, if they can be pulled together;
   - say how long a result can take while on a call before it stops being useful.
4. **Coverage review lead:** when a question could refer to several provisions, a clarifying question or a short list of the relevant passages? The tickets propose the short list.
5. **Program:** will a gateway key be available for the Monday demo?
