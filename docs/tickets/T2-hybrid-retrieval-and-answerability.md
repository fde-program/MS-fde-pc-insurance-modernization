# T2 Hybrid retrieval, answerability and gateway routing

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-7h, plus a manual ingestion run before the key expires |
| Depends on | T1 (passages and resolver); a manual Titan V2 access check through the gateway |
| Blocks | T3, T4 (retrieval metrics) |
| Status | Approved, not started |
| Client approval | Approved 2026-12-15 by email, without changes |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.3, 3.4 and "Model access". Requirements: W2-CR1, W2-CR8, W2-CR10, W2-CR14.

## User story

As an adjuster, I can describe the loss in the caller's words and still find the policy wording that applies, and when the policy does not address the question, I am told so instead of being shown a guess.

## Scope

In:
- The shared privacy boundary (document allow-list and question sanitization), reused by T3.
- Gateway endpoint setting in the existing Bedrock client factory, and the guard against direct AWS calls.
- An embedding contract and a Titan V2 adapter.
- Masked, resumable corpus embedding and a versioned local vector cache.
- BM25, dense search, RRF and the answerability step.
- Related-clause expansion.
- An optional caller-to-policy glossary for keyword expansion, kept only if T4 shows it helps.

Out:
- A vector database, an approximate index, a reranker or LLM query rewriting.
- Any change to Claim Brief behaviour.

## Acceptance criteria

1. **Gateway routing.**
   - A new optional setting, read in `Settings.from_env()` from `FDE_GATEWAY_BASE_URL`, makes the existing client factory create Bedrock clients with `endpoint_url = <base>/bedrock`. It is used by both the generation and the embedding paths.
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
5. **Privacy boundary (shared; T3 reuses it).** One sanitization module, defined in this ticket, guards every outgoing payload.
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
   - Vectors are stored under `.local/` (git-ignored), keyed by passage content hash.
   - The cache is accepted only when model id, dimensions, normalise flag and index version all match. Any mismatch rejects the whole cache; vectors are never mixed. Tested.
   - The index version changes when the chunking or masking rules change.
7. **Repeatable, resumable ingestion (W2-CR14).**
   - One manual command is used both for the first load and for every later document addition. It runs the T1 catalog and chunking, then embeds only passages whose content hash is not in the cache, rebuilds the index and regenerates the missing-documents report.
   - It resumes after interruption, backs off on throttling, and reports counts and failures without passage text.
   - Tests use a fake embedder that counts calls:
     - a second run with no document changes makes 0 embedding calls;
     - adding one document embeds only that document's passages;
     - changing one passage re-embeds only that passage;
     - vectors for removed or changed passages are dropped from the index.
   - [docs/operations.md](../operations.md) documents the steps to add documents and rerun.
   - The live command is run by the user, not by tests.
   - The Claim Brief keeps its single-attempt rule.
8. **Search.**
   - Exact in-memory search over the resolved document's passages only.
   - BM25 and dot-product dense rankings are fused with RRF.
   - With embeddings unavailable, BM25 alone still returns results, and the response says so.
9. **Answerability.**
   - A separate step decides whether the top passages are enough, using the raw BM25 score and the dense similarity, not the RRF score.
   - Thresholds are tuned on the T4 tuning subset only and recorded with the cache key.
   - Below threshold, the response is "No matching passage found in policy document <doc_id>", and no generation call is made. Tested.
10. **Related clauses.** When a top passage has catalog links, the linked passages are added as separate citable passages with a server label (for example "Endorsement JV-HO 312 changes this provision"). A test proves this on the JVM-HO-36699 hail deductible.
11. **Week 1 unchanged.** The existing test suite passes without modification, with every `AWS_*` and `FDE_*` variable unset.
12. **Live evidence.** The manual ingestion run records:
    - measured: the passage count, tokens, duration and failures;
    - estimated: the cost, computed from the measured tokens and the published rate, and labelled as an estimate.

## Technical references

- Client factory to extend: [app/modernization/bedrock.py](../../app/modernization/bedrock.py). Settings: [app/config.py](../../app/config.py).
- Contracts: [app/modernization/contracts.py](../../app/modernization/contracts.py). Extend; do not stretch `RetrievalHit` and do not build a parallel framework.
- Current keyword baseline (evidence only, unchanged): [app/modernization/local_baseline.py](../../app/modernization/local_baseline.py).
- Environment variable names go in `.env.example` without values. [docs/operations.md](../operations.md) explains the gateway settings.
- New modules (proposed): `app/modernization/policy_retrieval.py`, `app/modernization/embeddings.py`, `tests/test_policy_retrieval.py`, `tests/test_gateway_routing.py`, `tests/test_embeddings.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the independent review specifically tries to make a call reach the default AWS endpoint while FDE credentials are set.
