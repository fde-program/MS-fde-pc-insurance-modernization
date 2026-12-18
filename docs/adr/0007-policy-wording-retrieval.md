# ADR 0007: Policy-wording retrieval for a claim

Status: accepted (Week 2, spec version 2)

## Context

Adjusters search the same claim and policy more than once because callers and
repair shops describe a loss in different words from the policy. The claims
operations sponsor asked for an easier way to find the right part of a claim's
policy, and for evidence that it finds the right thing. The coverage review lead
confirmed the corpus for this week: 215 documents covering 182 policies, a sample
of a library of about 120,000 active policies (W2-CR14). Policy wording comes from
a separate document store, not from the Polaris mirror (findings D1, D2).

Week 1 kept policy wording out of scope (assumption A2), showed no amount for
JVM-CL-250902 (CR5) and allowed only three preset questions (A5). ADR 0002 keeps
claim decisions with people; ADR 0003 freezes coverage at first notice of loss;
ADR 0006 sets the Claim Brief model boundary. None of them is changed here.

Version 1 of the Week 2 spec proposed model-written answers over retrieved
passages. Version 2, approved by the coverage review lead on 2026-12-16, replaced
them with ranked passages only. The full rationale and measurements are in
[the Week 2 spec](../week-02/spec.md), [the evaluation](../week-02/evaluation.md)
and [the findings](../week-02/findings.md).

## Decisions

Each decision lists its consequences.

### 1. Policy wording in scope under "quote, don't decide"

Decision: a policy-wording panel on the claim page shows wording from the claim's
policy document. It never states whether a loss is covered, recommends a decision
or changes claim state. A fixed notice says the results are policy wording only
and the adjuster decides. This supersedes Week 1 A2 for the panel only.

Consequences: the adjuster still reads and interprets the wording. Decision
language in the panel's own text is checked against the Week 1 decision patterns
(0 hits; evaluation 5.1). A paraphrase outside those patterns would not be caught,
as in ADR 0006.

### 2. Retrieval only: ranked passages, no generated text

Decision: the panel shows at most K verbatim passages (`source_text`) with heading
path, server label and citation. No model writes an answer or an explanation.
Where the requirements say "answer" (W2-CR2, W2-CR13), it means this list.

Reason: less risk and less validation work. W2-CR4 (nothing quoted that the
documents do not say) and W2-CR9 (nothing leans toward a decision) are met by
construction, because every shown word is document text or a fixed server string.
No output guard for generated text is needed.

Trade-off: there is no plain-language explanation of how a passage relates to the
question; the adjuster reads the wording. The threshold filters by topic, not by
whether the policy answers the question: on the evaluation set 0 of 5 questions the
policy does not answer got "No matching passage" (finding D10, open with the
coverage review lead).

### 3. Date-of-loss document rule

Decision: claim, then policy, then the version in force on the date of loss: within
the term, the latest version effective on or before that date
(`PolicyCatalog.resolve`, `app/modernization/policy_documents.py`). The result is
exactly one of:
- the document with its selection reason, shown in the panel and document view;
- "No policy document found for this policy and date of loss";
- "Ambiguous version, manual review", with the candidates, when the date alone
  cannot pick one version (two candidates on a boundary day; W2-A3). A single
  candidate on a boundary day is returned with a boundary flag.

It never falls back to the nearest or latest document. Search sees only the
resolved document's passages, which is the cross-policy isolation guarantee.

Reason: the two homeowners form editions differ in material clauses, and 11
amended declarations replace earlier versions mid-term; for JVM-CL-260014 the
latest version gives the wrong Coverage A limit (findings D2, D3). Similarity
cannot choose a version.

Consequences: 0 cross-policy and 0 wrong-version results on the evaluation set.
Claims with no document are stated plainly and listed in the generated
missing-documents report; nothing is guessed (W2-CR6). The boundary-day rule
awaits the policy library manager's confirmation.

### 4. Document amounts (W2-CR7) and the missing-amount check

Decision: an amount stated in the policy document may be shown only as a quoted
passage with a citation, labelled "From the policy document". A declarations row
whose matching line in the claim's frozen coverage is "Not migrated" (read per line
through `coverage_view()`) says so. For a question asking for an amount, the server
checks the resolved document's declarations rows of that type, the passages linked
to them and provisions of that type that state an amount; only when none states it
does the panel say the amount is not stated in the document
(`AmountCheck`, `app/modernization/policy_results.py`). Retrieval failure alone
never means "missing". The check runs independently of K.

Unchanged: the claim coverage record for JVM-CL-250902 still says "Not migrated";
the tool never fills it in or turns a document figure into a coverage conclusion.
The Claim Brief, its prompt, its output guard and its fallback states are unchanged.
Week 1 CR5 is refined for policy-document quotes only.

Consequences: 0 unlabelled amounts and all amount cases correct on the evaluation
set (13/13 tuning, 3/3 held-out). Amount types the check recognises are a fixed
list; a new amount type needs a code change and tests.

### 5. Privacy boundary for every external call

Decision: one boundary (`PrivacyBoundary`, `app/modernization/policy_privacy.py`)
sits in front of every call that leaves our servers: corpus embedding,
evaluation-question embedding and query embedding.
- Documents: only an explicit allow-list of passage types and declarations fields
  is sent (policy wording, coverage and deductible lines, forms, the policy form row
  and water backup limits). Never sent: policy number, document id, named insured,
  residence premises, garaging address, vehicle reference, premiums, construction
  and scheduled items, or any `JVM-*` or `AS400-*` reference.
- Questions: length-limited, then scrubbed of the Week 1 patterns (references,
  emails, phone numbers), every policyholder name and address known to the catalog
  or the policy mirror, street addresses and vehicle references.
- Fail closed: if anything still matches after scrubbing, a reference fragment is
  joined by punctuation, or a known first and last name appear together in any form
  the masking does not rewrite whole (another order, a comma or other punctuation
  between them, any case), no external call is made. The adjuster gets local keyword
  results with a notice. The name-order refusal was added after the evaluation
  (pre-delivery review C01); it refuses only and changes no masking rule.

Consequences: 0 known private values in the 560 captured payloads (519 corpus, 41
question). The scrubber and its final check use the same family of known values and
patterns, so an unusual format of a known name could pass both; more negative
privacy tests are needed before real personal data is used. A change to the masking
rules changes the index version and the cache key (decision 10).

### 6. Path-based citations, checked on the server

Decision: each citation links to
`/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}`
(`app/routes/policy_documents.py`). The server checks `view_claim` and
`view_policy` (403 without them), that the document is the claim's resolved
document, and that the passage exists in it (404 otherwise). The page renders the document with the passage
highlighted and the selection reason in the header. The fragment `#p-<passage_id>`
only scrolls; the server never relies on it, because browsers do not send it.

Consequences: every evaluated citation link was valid and opened the cited passage
(tuning 107/107, held-out 29/29). Every role has both permissions today (W2-A9);
both are still checked.

### 7. Gateway route; no direct AWS call

Decision: every Bedrock call goes through the FDE gateway at
`{FDE_GATEWAY_BASE_URL}/bedrock`, set through one optional endpoint setting in the
existing client factory (`app/modernization/bedrock.py`). When the bearer token is
present, an https gateway URL is required; without it no client is created and the
call falls back with `not_configured`. The resolved endpoint is checked before the
first call, and `AWS_ENDPOINT_URL` variables cannot redirect it. Policy embeddings
always need the gateway. With neither token nor gateway set, the Claim Brief behaves
as in Week 1.

Consequences: the key cannot reach the default AWS endpoint by accident. Without a
gateway key, a question whose vector is already in the local cache (the evaluation
and demonstration questions) still gets hybrid results; any other question gets
keyword results with a notice (open question: key availability for the Monday
demo).

### 8. Embedding model and similarity

Decision: Amazon Titan Text Embeddings V2 (`amazon.titan-embed-text-v2:0`), 512
dimensions, normalised, the same model and settings for passages and questions;
similarity is the dot product, computed exactly in memory over the resolved
document's passages. Keyword search is BM25 over the same passages; the two
rankings are fused by reciprocal rank fusion (RRF, constant 60). A passage with a
BM25 score of 0 gets no BM25 contribution; ties are broken by `passage_id`. Week 2
makes embedding calls only.

Consequences: no vector database, approximate index or reranker; search is per
document, so exact search is enough. Vectors from another model or setting are
incompatible and are rejected (decision 9).

### 9. Structure-first, clause-level chunking

Decision: documents are parsed into structural passages: one clause, condition,
coverage item, declarations row or endorsement provision each. Exclusions keep
their lead-in so the negation is not lost. 800 characters is an upper limit, not a
target; only a longer unit would be split, at sentence boundaries. Body text is
never repeated in another passage; only the heading path and lead-in are.
Passages link to related passages (for example a deductible line and the
endorsement that replaces it), and related passages are added to results with a
server label, independently of K.

Consequences: 8,006 passages, the longest 394 characters, so no unit needed
splitting on this sample (findings section 2). Passage ids such as `exclusions-2`
are stable within a document and safe in a URL path.

### 10. Cache key and embedding deduplication

Decision: vectors live in one local SQLite file under `.local/`, keyed by the
SHA-256 of the exact sanitized text sent. The file is valid only for one cache key:
model id, dimensions, normalise flag and index version (chunking, privacy rules and
embedding input versions; currently `chunks-1+privacy-3+input-1`). Any difference
rejects the whole file, and search refuses a cache opened for another key.
Identical texts in different documents share one vector; passages and citations are
never shared. The ingestion command embeds only uncached texts, so a rerun with no
changed documents makes no calls.

Consequences: 6,453 eligible passages needed only 519 unique corpus embeddings.
Adding documents means rerunning the same command (`docs/operations.md`). The app
reads vectors once per document, so it is restarted after an ingestion run. The app
searches with whatever vectors the cache holds; a cache completeness check is not
built (handoff item).

Post-evaluation note (2026-12-18, trainer review of PR #23): the completeness check
is now built. When any embedding-eligible passage of a document has no valid cached
vector, search uses keywords with the keyword-only notice (`cache_incomplete`) and
makes no external call. An incomplete set is not kept, so after a same-key ingestion
run fills an already-open, compatible cache, the next question outside the cooldown
uses hybrid search without a restart. Every read checks the stored cache key again,
so a file replaced by a cache for another key is refused, not read. A cache missing
at start-up, a replaced cache and other ingestion runs still need a restart. Cache
key, thresholds and the frozen evaluation are unchanged
([evaluation](../week-02/evaluation.md#113-post-evaluation-fix-trainer-review-incomplete-vector-cache)).

### 11. K and thresholds tuned on the tuning subset, frozen before held-out

Decision: K, the BM25 and dense relevance thresholds and the keyword-only fallback
threshold live in `app/modernization/policy_retrieval_config.json`. They were chosen
on the 30 tuning cases by a selection rule fixed before tuning and frozen with the
cache key and input hashes before the single held-out run: hybrid K=5, BM25 >= 3.6,
dense >= 0.29, RRF 60; keyword-only BM25 >= 0.6. The answerability step applies the
thresholds to raw BM25 and dense scores, not the RRF score; results are never
padded, and when none pass the panel says "No matching passage found".

Consequences: a guard refuses another held-out run after any pipeline change. A
later change to K or the thresholds needs new held-out cases; the current held-out
results (evaluation section 3) must not be used to retune.

### 12. Pseudonymized claim identifier in policy-search logs

Decision: one metadata-only `policy_question` record per question (logger
`loss_desk.policy_search`). The claim is logged as a keyed hash of the claim number
(`ClaimPseudonymizer`), keyed by `LOSS_DESK_POLICY_LOG_KEY` or, when unset, a random
key made at start-up. The question text, the key and the raw claim number are never
logged; the access log shows policy routes as path templates.

Consequences: records for one claim can be grouped while the key is unchanged, but
not traced back to the claim number from the log alone. Without the environment
variable, identifiers change at every restart.

### 13. Contract choice

Decision: the embedding call uses a new `Embedder` protocol in
`app/modernization/contracts.py`, next to `ModelGateway`, with a Titan adapter
(`app/modernization/embeddings.py`) built on the existing Bedrock client factory.
Tests use fake normalised embedders; no parallel framework is introduced.

Consequences: tests need no network and no credentials (W2-CR10). Another embedding
provider would implement the same protocol and need a new cache key.

## Unchanged

ADRs 0001 to 0005 are checksum-pinned and untouched; ADR 0006 is unchanged. The
Claim Brief, the claim coverage record and the FNOL v1 contract behave as before.
