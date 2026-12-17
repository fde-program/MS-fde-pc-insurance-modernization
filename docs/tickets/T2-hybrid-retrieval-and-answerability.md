# T2 Hybrid retrieval, answerability and gateway routing

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-7h, plus a manual ingestion run before the key expires |
| Depends on | T1 (passages and resolver); a manual Titan V2 access check through the gateway |
| Blocks | T3, T4 (retrieval metrics) |
| Status | In progress on `feature/t2-hybrid-retrieval`; live ingestion partial (gateway throttling); open items below |
| Client approval | Version 2 (retrieval only) approved 2026-12-16 by email, confirmed with the full set; version 1 approved 2026-12-15 |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.3, 3.4 and "Model access". Requirements: W2-CR1, W2-CR8, W2-CR10, W2-CR13, W2-CR14.

Version 2 changes: embedding is the only external call; result count K and the relevance threshold are chosen on the tuning subset and frozen; the cache deduplicates identical embedding inputs; RRF tie and zero-score rules.

## User story

As an adjuster, I can describe the loss in the caller's words and still find the policy wording that applies, and when the policy does not address the question, I am told so instead of being shown a guess.

## Scope

In:
- The shared privacy boundary (document allow-list and question sanitization), reused by T3.
- Gateway endpoint setting in the existing Bedrock client factory, and the guard against direct AWS calls.
- An embedding contract and a Titan V2 adapter.
- Masked, resumable corpus embedding and a versioned local vector cache.
- BM25, dense search, RRF, the relevance threshold and the choice of K.
- Related-clause expansion.
- An optional caller-to-policy glossary for keyword expansion, kept only if T4 shows it helps.

Out:
- A vector database, an approximate index, a reranker, LLM query rewriting or any generation call.
- Any change to Claim Brief behaviour.

## Acceptance criteria

1. **Gateway routing.**
   - A new optional setting, read in `Settings.from_env()` from `FDE_GATEWAY_BASE_URL`, makes the existing client factory create Bedrock clients with `endpoint_url = <base>/bedrock`. Week 2 uses it for embedding only; the Claim Brief's generation client keeps working as today.
   - With the setting unset and no FDE token, the client is created exactly as today, and the existing `tests/test_bedrock_gateway.py` passes unmodified.
2. **No accidental direct AWS calls.**
   - When `AWS_BEARER_TOKEN_BEDROCK` is set and no gateway URL is configured, no client is created and the call returns the named `not_configured` fallback.
   - When the gateway is configured, the client's resolved endpoint (`client.meta.endpoint_url`) is checked against it before the first call.
   - A non-`https` gateway URL is rejected.
   - An `AWS_ENDPOINT_URL` or `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` variable cannot redirect calls away from the configured gateway.
   - The token value is never read into settings or logged; only its presence is checked.
   - Each rule has a test with a stubbed client factory.
3. **Embedding contract.**
   - An embedding contract is added next to `ModelGateway` in `contracts.py`. The adapter calls `amazon.titan-embed-text-v2:0` through the gateway with `dimensions=512, normalize=true`.
   - Failures map to the existing named fallback reasons and never raise to the page.
   - Tests use a fake, normalised embedder and no network.
4. **Same model for passages and questions.**
   - A query vector whose model id or length does not match the index is refused, with a test.
   - Each vector's norm must be within 0.99-1.01, checked on load and on each query, with a test.
5. **Privacy boundary (shared; T3 reuses it).** One sanitization module, defined in this ticket, guards every outgoing payload: corpus embedding, evaluation-question embedding and query embedding.
   - **Documents:** only an explicit allow-list of declarations fields and passage types is embedded. Never sent: policy number, document id, named insured, residence premises, garaging address, vehicle reference, and any `JVM-*` or `AS400-*` reference in passage text. A test asserts the exact allow-list.
   - **Questions:** limited to a maximum length (proposed 300 characters), then scrubbed of:
     - the Week 1 patterns (`JVM-*` and `AS400-*` references, emails, phone numbers);
     - every policyholder name and address known to the catalog or the policy mirror, not only the current claim's;
     - street-address and vehicle-reference patterns.
   - **Fail closed:** if anything still matches a detection pattern after scrubbing, no external call is made. The adjuster gets local keyword results and passages only, with a notice.
   - **Tests:**
     - a test captures the corpus embedding payloads for all 215 documents and asserts that none contains a never-sent value (W2-CR8);
     - a table-driven test covers questions containing the current claim's holder details, another policyholder's name and address, and spelling and format variants (case, initials, abbreviated street types).
     - Each case asserts the value is absent from the payload, or that no external call was made.
6. **Cache.**
   - Vectors are stored in one SQLite file under `.local/` (git-ignored), keyed by the SHA-256 hash of the exact sanitized embedding text (passage content hash), which contains no document id.
   - Identical texts in different documents share one vector; each document keeps its own passage list, so passages and citations are never shared. A shared vector is dropped only when no active passage uses it. Tested with two documents holding the same clause.
   - The cache is accepted only when model id, dimensions, normalise flag and index version all match. Any mismatch rejects the whole cache; vectors are never mixed. Tested.
   - The index version changes when the chunking or masking rules change.
7. **Repeatable, resumable ingestion (W2-CR14).**
   - One manual command is used both for the first load and for every later document addition. It runs the T1 catalog and chunking, then embeds only passages whose content hash is not in the cache, rebuilds the index and regenerates the missing-documents report.
   - It resumes after interruption, backs off on throttling, and reports counts and failures without passage text.
   - Tests use a fake embedder that counts calls:
     - a second run with no document changes makes 0 embedding calls;
     - adding one document embeds only that document's passages whose text is not already cached;
     - changing one passage re-embeds only that passage;
     - vectors for removed or changed passages are dropped from the index.
   - [docs/operations.md](../operations.md) documents the steps to add documents and rerun.
   - The live command is run by the user, not by tests.
   - The Claim Brief keeps its single-attempt rule.
8. **Search.**
   - Exact in-memory search over the resolved document's passages only.
   - BM25 and dot-product dense rankings are fused with RRF. A passage with a BM25 score of 0 gets no BM25 contribution; ties are broken by `passage_id` order. Tested.
   - With embeddings unavailable, BM25 alone still returns results, and the response says so.
9. **Answerability, relevance threshold and K.**
   - A separate step applies a relevance threshold to each ranked passage, using the raw BM25 score and the dense similarity, not the RRF score.
   - At most K passages that pass the threshold are returned. Results are never padded: if fewer pass, fewer are returned; if none pass, the response is "No matching passage found in policy document <doc_id>". Tested.
   - K is not hard-coded. K=3 and K=5 are compared on the T4 tuning subset on: Recall@K; Precision@K; no-match accuracy (unanswerable cases correctly answered "no match", and answerable cases not wrongly answered "no match"); critical required passages missed; and adjuster reading effort (passages and characters shown per question).
   - K is chosen as the best balance between completeness and reading effort. The figures for both values and the written rationale are recorded with the frozen configuration.
   - K and the thresholds are frozen in a committed configuration file, with the cache key, before the held-out evaluation. The T4 harness refuses a held-out run without it. Tested.
10. **Related clauses.** When a returned passage has catalog links, the linked passages are added as separate citable passages with a server label (for example "Endorsement JV-HO 312 changes this provision"). They are added independently of K and do not count toward it. A test proves this on the JVM-HO-36699 hail deductible.
11. **Week 1 unchanged.** The existing test suite passes without modification, with every `AWS_*` and `FDE_*` variable unset.
12. **Live evidence.** The manual ingestion run records:
    - measured: the passage count, the number of unique texts embedded after deduplication, tokens, duration and failures;
    - measured: the latency of each evaluation-question embedding call, used as the live response-time figure (T4 AC12);
    - estimated: the cost, computed from the measured tokens and the published rate, and labelled as an estimate.

## Technical references

- Client factory to extend: [app/modernization/bedrock.py](../../app/modernization/bedrock.py). Settings: [app/config.py](../../app/config.py).
- Contracts: [app/modernization/contracts.py](../../app/modernization/contracts.py). Extend; do not stretch `RetrievalHit` and do not build a parallel framework.
- Current keyword baseline (evidence only, unchanged): [app/modernization/local_baseline.py](../../app/modernization/local_baseline.py).
- Environment variable names go in `.env.example` without values. [docs/operations.md](../operations.md) explains the gateway settings.
- New modules (proposed): `app/modernization/policy_retrieval.py`, `app/modernization/embeddings.py`, `tests/test_policy_retrieval.py`, `tests/test_gateway_routing.py`, `tests/test_embeddings.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the independent review specifically tries to make a call reach the default AWS endpoint while FDE credentials are set.

## Open items before T2 is done

Found in the pre-ingestion review. They change no stored vector, so they were fixed after the first live ingestion run and before the T2 pull request.

| ID | Item | State |
|---|---|---|
| F02 | A hand-built route could point the client at an AWS or plain-http endpoint | Fixed: every client creation applies the gateway URL checks |
| F03 | An evaluation plan with every question kept local counted as complete and pruned the evaluation vectors | Fixed: such a plan stops the run before anything is reset, sent or pruned |
| F05 | Keyword search scored the raw question, so naming the policyholder could rank identity-only declarations rows | Fixed: identifying values are removed from the keyword query and identity-only rows are never results; other local-only rows stay searchable |
| F06 | The searcher did not check the cache key of a cache it was given | Fixed: a cache for another key is refused; restart the app after ingestion (operations) |
| F08 | A test expected the committed retrieval configuration to be a draft | Fixed: the refusal is tested on a prepared draft file |
| - | Cache path and `--reset-cache` | Fixed: the path must be a `.sqlite3` file inside `.local/`; reset deletes only a vector cache |
| - | Live evidence (AC12) | Open: 300 of 560 inputs embedded; the run stopped on persistent gateway throttling. Rerun `--live` without `--reset-cache` to finish |
| - | K and thresholds (AC9) | Open: tuned on the tuning subset once every vector is present, then frozen |
