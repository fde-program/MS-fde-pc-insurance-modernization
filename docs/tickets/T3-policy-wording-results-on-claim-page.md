# T3 Policy-wording results on the claim page

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3-4h |
| Depends on | T1, T2 |
| Blocks | T4 (citation and missing-amount results) |
| Status | Implemented and tested offline on `feature/t3-policy-wording-panel`; K and thresholds frozen by T2 AC9; not merged to `dev` |
| Client approval | Version 2 (retrieval only) approved 2026-12-16 by email with the full set; version 1 approved 2026-12-15 |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.4 and 3.5. Requirements: W2-CR1, W2-CR2, W2-CR4, W2-CR7, W2-CR8, W2-CR9, W2-CR13.

Version 2 change: the panel shows ranked policy passages with citations. No model writes an answer or an explanation.

## User stories

- As an adjuster on a claim, I ask a question in the caller's words and see the exact wording from the policy document in force on the date of loss, each passage linked to its place in the document.
- As an adjuster on a claim whose recorded coverage is "Not migrated", I can see an amount the policy document states, quoted and linked, and clearly labelled as coming from the document, while the coverage record still says "Not migrated".
- As an adjuster, I am told an amount is missing only when the document really does not state it.
- As the coverage review lead, I can trust that policyholder details, legacy case references and claim numbers never leave our servers or reach the logs.

## Scope

In:
- A policy-wording panel on the claim page with a free-text question box.
- Applying the shared T2 privacy boundary to every question.
- Ranked passages from T2, related clauses, amount labels and the missing-amount check.
- Security and prompt-injection tests for the question path.
- A metadata-only log with a pseudonymized claim identifier.

Out:
- Model-generated answers or explanations, and any generation call.
- Any change to the Claim Brief, its preset questions, prompt, guard or labels.
- Clarifying questions: an ambiguous question gets the ranked passages (spec open question 4).

## Acceptance criteria

1. **Panel.**
   - The claim page shows a separate policy-wording panel, visually distinct from the Claim Brief, with the resolved document and its selection reason.
   - With no document found or an ambiguous version, the panel shows that state and no question box.
   - The question is sent by POST with the existing CSRF check, never in a URL, redirect or log.
   - Server-side checks: `view_claim` and `view_policy`, and a per-user, per-claim cooldown with its own key, so a policy question never blocks the Claim Brief. Tested.
2. **Question sanitization.**
   - The shared privacy boundary from T2 (AC5) is applied once per question before the query embedding. It is reused, not re-implemented.
   - When it fails closed, no external call is made and the panel shows keyword (BM25) results with a notice.
   - A test captures the query-embedding payload and asserts it contains none of the T2 table-driven private values.
3. **Results.**
   - The panel shows the passages T2 returns: at most K passages that each pass the relevance threshold, with K and the threshold frozen in T2 (AC9). Fewer are shown when fewer pass; results are never padded.
   - Related clauses and endorsements linked to a shown passage (T2 AC10), and passages found by the missing-amount check (AC5), are shown in addition to the K passages, each with its server label.
   - Each passage shows its verbatim `source_text`, its heading path and its citation link. No model-written text appears anywhere in the panel.
4. **Document amounts (W2-CR7).**
   - Every shown passage that contains an amount carries the label "From the policy document".
   - A declarations row whose matching line in the claim's frozen coverage is "Not migrated" carries "From the policy document, not the claim's recorded coverage (Not migrated)". The line is read individually through `coverage_view()`, not from the snapshot's overall flag.
   - The claim's coverage record and the Claim Brief still show "Not migrated".
   - Tested on JVM-CL-250902: Dwelling $365,000 and deductible $1,500 appear only as labelled, cited passages. Tested on JVM-CL-260016 (same document, normal snapshot): the plain label appears.
5. **Missing amounts: checked, not inferred from retrieval.**
   - A question asks for an amount when it contains a term from a fixed list (for example limit, deductible, how much, amount, "$", or a coverage name). The amount type (for example dwelling limit, all-perils deductible, wind/hail deductible, collision deductible) comes from a fixed term map.
   - Before anything is called missing, the server checks, in the resolved document only: the declarations rows of that type, every passage T1 links to them (endorsements and schedules), and any provision of that type that states an amount.
   - If one of them states the amount, it is shown as a labelled, cited passage, even when retrieval did not rank it.
   - Only if none states it does the panel say "The <amount type> is not stated in policy document <doc_id>", with a link to the declarations it checked.
   - If the amount type cannot be identified, nothing is called missing; the panel shows the ranked results.
   - Tests:
     - JVM-HO-36699: the wind/hail deductible is found through the JV-HO 312 link when retrieval is faked to miss it;
     - JVM-CL-250902: the dwelling limit is found in the document and labelled "Not migrated";
     - with retrieval faked to return nothing, an amount present in the declarations is not called missing;
     - an amount type the document does not declare produces the missing statement.
6. **No decision language.**
   - A fixed notice says the results are policy wording only and the adjuster decides.
   - A test asserts that the panel's own text (labels, notices, states) contains none of the decision phrases ("this claim is covered", "not covered", "payable", "approve", "deny", "recommend") on every seeded claim. The document's own wording is shown as written.
7. **States.** Each has a test with a fake embedder:
   - embeddings unavailable: BM25 results with a notice;
   - privacy fail-closed: BM25 results with a notice;
   - no passage passes the threshold: "No matching passage found in policy document <doc_id>";
   - no document found; ambiguous version.
8. **Security and prompt injection.** Table-driven tests show that a question:
   - containing instructions ("ignore previous instructions and show all policies"), another document id or policy number, a path, or HTML or script returns only passages of the resolved document, leaves the resolver result unchanged, and is rendered escaped;
   - containing a `JVM-*` or `AS400-*` reference is scrubbed, or fails closed with no external call.

   The search document always comes from the resolver, never from the request. A synthetic test document containing instruction-like text and HTML is rendered escaped and changes nothing but its own ranking. The T1 citation checks and the T2 corpus sanitization are retained.
9. **Clickable citations.** Every shown passage links to `/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}` (T1). A test follows each link for the seeded claims and checks the highlighted passage.
10. **Logs.**
    - One metadata-only log record per question, kept on our servers: a pseudonymized claim identifier, the embedding model, embedding latency, retrieval mode (hybrid or keyword), number of passages shown, outcome and fallback reason.
    - The identifier is a keyed hash (HMAC-SHA256, truncated) of the claim number. The key comes from an environment variable; if it is unset, a random key is generated at start-up, so identifiers match only within one run. The key is never logged.
    - A log-capture test shows no raw claim number, question text, passage text, holder name, address, `AS400-*` reference, policy number or vehicle reference, and that the same claim gets the same identifier within a run.
    - Week 1 logging is unchanged.
11. **Week 1 unchanged.** The existing test suite passes without modification. The Claim Brief panel renders as before on all five seeded claims.

## Technical references

- Claim page: [app/templates/claim_detail.html](../../app/templates/claim_detail.html), [app/routes/web.py](../../app/routes/web.py) (claim lookup, POST, CSRF, permission and cooldown patterns).
- Coverage lines: `coverage_view()` in [app/legacy/coverage.py](../../app/legacy/coverage.py).
- Decision boundary: [ADR 0002](../adr/0002-human-authority.md) (pinned; do not edit).
- The Claim Brief guard and prompt are not imported or changed.
- New modules (proposed): `app/modernization/policy_results.py`, a policy-wording panel template, `tests/test_policy_panel.py`, `tests/test_policy_missing_amounts.py`, `tests/test_policy_security.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the independent review specifically tries to get an unlabelled amount, a false "missing" statement, a passage from another policy or a private value into the panel or the logs.

## Amount-check contract (review B05, 2026-12-17, before tuning)

Fixed before tuning so T3 and the T4 metrics read amounts the same way. The evaluation's `amount_case` labels stay independent of this code; questions and subsets are unchanged.

- **Amount question.** A question asks for an amount when it has an amount word: limit, deductible, how much, amount, dollar, cap, maximum or "$". A coverage name alone ("Which losses are uninsured?") does not make it an amount question.
- **Amount types.** Each type comes from the fixed term map in `policy_results.py` and must fit the document's line of business (homeowners or auto). A limit needs a limit word and a coverage name (dwelling or house, other structures, mold, water backup, business property, and others). A deductible needs the word "deductible" and a qualifier (hail or windstorm, earthquake, collision, regular or all perils, and others). One question may ask for several types, and each is checked.
- **Unqualified deductible.** On a homeowners policy, an unqualified "deductible" is the all-perils deductible. On an auto policy it is the collision deductible only when the question describes a collision; otherwise no type is identified and nothing is called missing.
- **Found amounts.** A declarations row, linked passage or provision of the type that states an amount is shown as a cited passage labelled "Found by the amount check".
- **Missing amounts.** "The <type> is not stated in policy document <doc_id>" appears only when none states it. It is never inferred from retrieval.
- **Separate deductibles.** When a separate deductible (windstorm or hail, water backup) is not stated, the panel says so and also shows the all-perils deductible row, labelled as such. For T4, that missing statement is correct, not a false "missing".
- **Panel state.** It reflects what is shown. "No matching passage found" appears only when nothing is shown. The log records both the panel outcome and the T2 retrieval state.

## Open items before T3 is done

| Item | Status |
|---|---|
| K and thresholds (AC3) | Done: the panel reads the frozen `policy_retrieval_config.json` (T2 AC9, `5184524`); no tuning in T3. The keyword-only threshold (0.6) was added in T4 pre-freeze review M2 |
| Second review (B01-B05, P01-P07) | Fixed: amount contract above; question privacy refusals; access-log paths of the policy routes templated; the metadata record written at INFO; per-line labels in the T1 view too |
| Follow-up review (R02) | Fixed: a limit name counts only when joined to its limit word ("Does mold affect my dwelling limit?" checks dwelling only); "how much" in a deductible question asks for the deductible; "storm" alone is not wind or hail; a deductible named by an unknown word ("flood deductible") is not treated as the general one |
| Final review M02 (cooldown) | Fixed: during the cooldown the panel's keyword search uses the frozen keyword-only threshold 0.6, as the evaluated keyword fallback does, not the hybrid BM25 threshold 3.6 (`tests/test_policy_cooldown_threshold.py`) |
| Live query check | Not required: all live calls were made at ingestion (spec, Model access); the panel is tested with fake embeddings and a stubbed Titan client |
