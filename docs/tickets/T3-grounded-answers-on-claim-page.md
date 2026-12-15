# T3 Grounded policy-wording answers on the claim page

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 4-6h, plus the gated live answer review before the key expires |
| Depends on | T1, T2 |
| Blocks | T4 (live answer review) |
| Status | Approved, not started |
| Client approval | Approved 2026-12-15 by email, without changes |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.4 and 3.5. Requirements: W2-CR1, W2-CR2, W2-CR4, W2-CR7, W2-CR8, W2-CR9.

## User stories

- As an adjuster on a claim, I ask a question in the caller's words and get the relevant wording from the policy document in force on the date of loss, with every statement linked to the exact passage.
- As an adjuster on a claim whose recorded coverage is "Not migrated", I can see an amount the policy document states, quoted and linked, and clearly labelled as coming from the document, while the coverage record still says "Not migrated".
- As the coverage review lead, I can trust that policyholder details and legacy case references never leave our servers when the tool answers.

## Scope

In:
- A policy-wording panel on the claim page with a free-text question box.
- Applying the shared T2 privacy boundary to every question; prompt-injection controls.
- A generation call through the gateway.
- An extractive answer format with server-inserted quotes and amounts.
- Policy-specific validation and the fallback to passages.

Out:
- Any change to the Claim Brief, its preset questions, prompt, guard or labels.
- Clarifying questions: an ambiguous question gets a short list of the relevant passages (spec open question 4).

## Acceptance criteria

1. **Panel.**
   - The claim page shows a separate policy-wording panel, visually distinct from the Claim Brief, with the resolved document and its selection reason.
   - With no document found or an ambiguous version, the panel shows that state and no question box.
   - Server-side checks: `view_claim` and `view_policy`, and a per-user, per-claim cooldown like the Claim Brief's.
2. **Question sanitization.**
   - The shared privacy boundary from T2 (AC5) is applied once per question, and its output is used for both the query embedding and the generation call. It is reused, not re-implemented.
   - When it fails closed, no generation call is made, and the panel shows local keyword results and passages only, with a notice.
   - A test asserts that the same sanitized text reaches both captured payloads, and that neither contains the T2 table-driven private values.
3. **Model input.**
   - Instructions, the sanitized question and the passages travel in separate fields, with passages wrapped as untrusted data and given as aliases P1, P2, and so on.
   - Passages are built from the T2 document allow-list.
   - No `JVM-*` or `AS400-*` reference, holder name, address, garaging address or vehicle reference appears in the captured request for any seeded claim (W2-CR8).
   - The model has no tools.
4. **Answer format.**
   - The model returns JSON selecting passage aliases and a short plain-language note for each.
   - The server inserts every quote and every amount from `source_text`. A model-written amount, or a quote not found in the cited passage, causes the answer to be withheld.
   - Each note is shown below its verbatim quote and labelled as an explanation, with the quoted wording governing. Notes have a maximum length (proposed 200 characters).
5. **Document amounts (W2-CR7).**
   - Every amount shown carries the label "From the policy document".
   - Where the claim's frozen coverage for that line is "Not migrated", the label reads "From the policy document, not the claim's recorded coverage (Not migrated)".
   - The claim's coverage record and the Claim Brief still show "Not migrated". Tested on JVM-CL-250902: Dwelling $365,000 and deductible $1,500 appear only as labelled, cited quotes.
   - Tested on JVM-CL-260016 (same document, normal snapshot): the plain document label appears.
   - When the document does not state the amount asked about, the answer says the amount is missing from the document.
6. **Policy-specific validation.** The answer is withheld if any of these is true:
   - it is not valid JSON;
   - a statement has no citation;
   - an alias is outside the retrieved and expanded set;
   - an amount is not tied to its citation;
   - it contains decision language about this claim ("this claim is covered", "not covered", "excluded", "payable", "approve", "deny", "recommend");
   - it says the claim's coverage equals a document amount;
   - it echoes a never-sent string;
   - a note is unsupported by, or contradicts, its cited passage, as far as can be checked deterministically:
     - every number, time limit or amount in a note must appear in the cited passage (for example, a note saying "immediately" or "30 days" on a passage that says "within 60 days" is rejected);
     - a note on an exclusion or limitation passage must not state that the loss is insured or paid;
     - a note must not drop or reverse a negation present in the passage.

   Neutral policy phrasing such as "the policy excludes ..." is allowed. Semantic errors that these rules cannot catch are checked by hand in the live answer review (AC11). The final rule list lives in code with a table-driven test. The Claim Brief guard is not imported, modified or weakened.
7. **Fallbacks.**
   - When the model is unavailable, the answer is withheld, or answerability fails, the panel shows the ranked passages with their links under the Week 1 fallback notice, or "No matching passage found".
   - Each state has a test with a fake gateway.
8. **Clickable citations.** Every citation in a shown answer links to `/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}` (T1). A test follows each link for the seeded claims and checks the highlighted passage.
9. **Logs.**
   - One metadata-only log record per question, kept on our servers: the internal Loss Desk claim number (`JVM-CL-*`, as in the Week 1 logs), provider, model, prompt version, token counts, latency, outcome, failing rule.
   - A log-capture test shows no question text, passage text, holder name, address, `AS400-*` legacy reference, policy number or vehicle reference.
   - The claim number is never sent to the model.
10. **Week 1 unchanged.** The existing test suite passes without modification. The Claim Brief panel renders as before on all five seeded claims.
11. **Live answer review (manual, user only).**
    - A gated script, dry run by default, runs the T4 claim-based cases through the gateway before Thursday 2026-12-17 12:05 PM.
    - It records outcome, rule, tokens and latency per run, and accepted answers for review by hand.
    - The review marks each accepted note as supported, unsupported or contradictory against its cited passage, with negation, time-limit and exclusion cases included.
    - No test makes a live call.

## Technical references

- Reuse the mechanisms, not the rules: [app/modernization/claim_brief_model.py](../../app/modernization/claim_brief_model.py) (aliases, scrubbing, JSON parsing, logging pattern). Its guard and prompt stay unchanged.
- Model boundary: [ADR 0006](../adr/0006-claim-brief-model-boundary.md). Decision boundary: [ADR 0002](../adr/0002-human-authority.md) (pinned; do not edit).
- Claim page: [app/templates/claim_detail.html](../../app/templates/claim_detail.html), [app/routes/web.py](../../app/routes/web.py).
- Live check pattern: [scripts/brief_live_check.py](../../scripts/brief_live_check.py).
- New modules (proposed): `app/modernization/policy_answers.py`, a policy-wording panel template, `scripts/policy_live_check.py`, `tests/test_policy_answers_privacy.py`, `tests/test_policy_answers_validation.py`, `tests/test_policy_panel.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the independent review specifically tries to get a model-written amount, a coverage conclusion or a private value past the validation.
