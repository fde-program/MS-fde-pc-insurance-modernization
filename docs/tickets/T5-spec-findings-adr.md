# T5 Spec, data findings and ADR 0007

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-3h |
| Depends on | None to start. Final figures come from T1, T2 and T4 |
| Blocks | None |
| Status | Revised in spec version 2, pending re-approval |
| Client approval | Version 1 approved 2026-12-15 by email; version 2 (retrieval only) pending: the reviewer could not open the file on 2026-12-16 |

Spec: [Week 2 spec](../week-02/spec.md). Requirements: W2-CR6, W2-CR7, W2-CR11, W2-CR14.

## User stories

- As the claims operations sponsor, I get the spec, user stories, tickets and anything in the data I should know.
- As a future engineer, I can see why policy wording entered scope and which rules keep it from becoming a coverage decision.

## Scope

In:
- The Week 2 spec kept current.
- ADR 0007.
- Data findings with measured figures.
- The missing-documents report in the findings.
- The confirmed corpus scope (W2-CR14) and the repeatable ingestion steps.
- Future scalability notes.

Out:
- Edits to ADRs 0001 to 0006.

## Acceptance criteria

1. **ADR 0007** (`docs/adr/0007-policy-wording-retrieval.md`) records the context, the decision and the consequences for each of these:
   - policy wording in scope under "quote, don't decide";
   - retrieval only: ranked passages with citations and no generated answers or explanations (spec version 2), with the reason (less risk and validation work; W2-CR4 and W2-CR9 met by construction) and the trade-off (no plain-language explanation; the adjuster reads the wording);
   - the date-of-loss document rule with the selection reason, ambiguity and boundary handling, and "no document found, never guess";
   - W2-CR7 for document quotes, the missing-amount check, and that the Claim Brief and the coverage record are unchanged;
   - the privacy boundary for every external call, including the document field allow-list and fail-closed question handling;
   - path-based passage citations, checked on the server;
   - the gateway route and the no-direct-AWS rule;
   - Titan Text Embeddings V2 at 512 normalised dimensions with dot-product similarity;
   - structure-first, clause-level chunking;
   - the cache key and embedding deduplication;
   - K and the relevance threshold chosen on the tuning subset and frozen before the held-out evaluation;
   - the pseudonymized claim identifier in policy-search logs;
   - the contract choice.

   ADRs 0001 to 0005 are checksum-pinned and untouched, and ADR 0006 is unchanged.
2. **Data findings** (`docs/week-02/findings.md`) cover D1 to D10 from the spec, with:
   - the measured passage count and longest passage (from T1);
   - the measured ingestion tokens, unique texts embedded, duration and cost (from T2), each labelled as measured or estimated;
   - the generated missing-documents report.
3. **Assumption checks.** Both client assumptions (the contractor's tests pass; everything is in Polaris) are stated with the evidence, in neutral terms.
4. **Corpus scope and open questions.**
   - The findings record the confirmed corpus scope (W2-CR14): the 215-document, 182-policy sample of a library of about 120,000 active policies.
   - They state that adding documents later means rerunning the T2 ingestion command.
   - The remaining questions in spec section 9 are listed with owner and status.
5. **Future scalability.** The spec section is kept, with every figure labelled as an estimate, and adds no infrastructure.
6. **Approval record.** The ticket index records the client approval date, channel and conditions for T1 to T5, for spec version 1 and for the version 2 resubmission.
7. **ASCII.** The docs are ASCII, and the docs check passes.

## Technical references

- Existing ADRs: [docs/adr/](../adr/0006-claim-brief-model-boundary.md) (0001 to 0005 pinned; 0006 unchanged).
- Week 1 spec, for the superseded items: [docs/week-01/spec.md](../week-01/spec.md).
- Repository map and architecture docs to update if a claim becomes untrue: [docs/architecture.md](../architecture.md), [docs/repository-map.md](../repository-map.md).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
