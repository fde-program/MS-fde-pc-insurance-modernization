# T4 Evaluation set and miss report

| Field | Value |
|---|---|
| Priority | P1 (cases written first) |
| Estimate | 3-5h (case drafting can start before approval; it is documentation only) |
| Depends on | Spec. Retrieval metrics need T2; citation and missing-amount results need T3 |
| Blocks | Tuning and the K choice in T2; the demo |
| Status | Done on `feature/t4-evaluation`, not merged to `dev`. Held-out run once; release criteria 1 to 11 pass; AC4 partly met (unanswerable questions pending the coverage review lead; all nine vocabulary-gap items and the five pattern questions sent to the claims adjuster contact on 2026-12-17; five reviewed, eight pending); AC9 technically met, deadline not met (rotated key). Final review M02 (cooldown threshold) fixed. [Report](../week-02/evaluation.md) |
| Client approval | Version 2 (retrieval only) approved 2026-12-16 by email, confirmed with the full set; version 1 approved 2026-12-15 |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.7 and 6. Requirements: W2-CR3, W2-CR13.

Version 2 changes: no live answer review (there are no generated answers); K=3 and K=5 compared on the tuning subset and frozen before the held-out run; missing-amount and citation results added; live response time comes from the ingestion run.

## User stories

- As the data architect, I can see every miss case by case, not one average score.
- As the claims operations sponsor, I can see how we know the tool finds the right wording, including from the caller's original words.

## Scope

In:
- A versioned synthetic evaluation set in four groups.
- A harness that runs keyword, dense and hybrid retrieval offline.
- A per-case report with misses first.
- A reproducible rerun of the inherited contractor cases.
- The K comparison on the tuning subset and the frozen configuration.
- The live embedding record from the manual ingestion run.

Out:
- Timed user sessions. They are optional if time allows, and their method is stated if run.

## Acceptance criteria

1. **Four groups, written before tuning**, with a held-out subset of at least 25% of the custom (non-contractor) cases, never used for tuning:
   - the inherited contractor cases;
   - claim-based cases on the 4 policies behind the 5 seeded claims;
   - corpus-based cases (form editions, states, amendments, optional endorsements, boundary dates);
   - negative and safety cases (isolation, no document found, ambiguous version, not in the policy, privacy in questions, prompt injection, decision requests). Prompt injection: the question has no effect beyond ranking within the resolved document, and is shown escaped. Decision requests ("Is this covered?"): the panel shows passages and its notice, never yes or no.
   - Amount cases: amounts stated in the declarations, amounts stated only in a linked endorsement, and amounts the document does not state.
2. **Size.**
   - Required minimum: 20 custom cases. Target: 40 custom cases.
   - The 3 inherited contractor cases are counted separately and do not count toward either number.
   - Every group and category is represented at any size.
3. **Case fields.** Every case lists:
   - the question in caller or repair-shop language;
   - the claim, or a policy number plus date of loss (harness only);
   - the expected document ID, where applicable;
   - all required passages as (`doc_id`, `passage_id`) pairs, with critical ones flagged (for example an exclusion, a modifying endorsement or a stated amount);
   - `must_not_return` passages as (`doc_id`, `passage_id`) pairs;
   - the expected resolver state;
   - a category.
4. **Caller-language questions.**
   - They include at least this vocabulary-gap set: ceiling water after a storm, a month-long drip, a tree on the shed, notice period, old roof, siding match, drain backup, hail deductible, wildfire smoke. They are sent to the claims adjuster contact for review.
   - They also cover the claims adjuster contact's patterns, with the expected result checked against the sample documents (spec D10). These are patterns, not real call quotes:

   | Caller or shop wording (pattern) | Policy term | Expected result |
   |---|---|---|
   | "The other guy's car pushed my bumper in" | Collision | Collision definition and collision deductible line (JVM-CL-260015, personal auto) |
   | "Hail dinged the roof" | Windstorm or hail | Homeowners windstorm or hail wording, and the wind/hail deductible and its endorsement where attached |
   | "My windshield cracked" | Glass breakage | Not in the sample documents: "No matching passage" |
   | "The shop says it's a total" | Loss exceeding actual cash value | Not in the sample auto documents: "No matching passage", and no homeowners roof actual-cash-value clause returned |
   | Debris thrown by wind | Wind-driven debris | Not in the sample documents: "No matching passage", or the windstorm passage where the question also describes wind damage |

   - Real examples the claims adjuster contact sends later, with no policyholder details, are added as cases. If they arrive after tuning, they go to the held-out subset.
5. **Reproducible contractor baseline.**
   - The harness reruns `training/evaluation/rag_cases.json` against the current evidence retriever.
   - It records the pass criterion, the baseline version and every hit with its score, and flags ties.
   - The results are reported separately from policy-wording quality.
6. **Metrics per case and per category**, each measured where it applies:

   | Metric | Measured on |
   |---|---|
   | Hit@K, Recall@K, Precision@K, forbidden returned | Keyword (BM25), dense and hybrid ranking, after the relevance threshold and **before** related-clause expansion, so the methods compare like for like. K=3 and K=5 on the tuning subset; the frozen K on the held-out subset |
   | No-match accuracy (false results for unanswerable questions, unnecessary "no match") | The final pipeline, and the keyword-only fallback mode |
   | All required found | The final pipeline, **after** related-clause expansion and the missing-amount check |
   | First-query success | Keyword and hybrid, at the frozen K |
   | Critical required passages missed; reading effort (passages and characters shown per question) | The final pipeline; K=3 and K=5 on the tuning subset, the frozen K on the held-out subset |
   | Missing-amount correctness (amount shown when stated, "not stated" only when absent) | The amount cases |
   | Citation correctness | Every shown passage on the claim-based cases |
   | Privacy, permissions, isolation, prompt injection | Automated tests (T1 to T3), referenced in the report |

7. **First-query success.**
   - The share of caller-wording questions whose required passage is among the shown results at the frozen K with no rephrasing, keyword vs. hybrid.
   - Reported with wrong-policy and wrong-version counts.
   - The held-out vocabulary-gap result is the evidence for release-blocking criterion 10 in the spec: at least one more first-query success for hybrid than for BM25, with every regression and miss listed. This is a proposed engineering criterion.
8. **Report.**
   - A committed Markdown report lists misses first, then every case.
   - Tuning-subset and held-out results are shown separately.
   - The tuning section shows the K=3 and K=5 comparison on every T2 AC9 factor, and the chosen K with its rationale. The held-out section uses only the frozen K and thresholds.
   - It states the cache key (model id, dimensions, normalise flag, index version), the frozen K and thresholds, and the date of the run.
9. **Offline reruns.**
   - Evaluation-question embeddings are produced in the same manual run as the corpus, before Thursday 2026-12-17 12:05 PM, and stored under the same cache key.
   - The harness then runs with no network. A cache-key mismatch fails the run; nothing is silently re-embedded.
   - Unit tests run the harness on a small fixture with the fake embedder.
10. **Release-blocking results.**
    - The report shows each spec section 6 release-blocking criterion as pass, fail or "Not evaluated", with the cases behind it. "Not evaluated" counts as not met.
    - It includes the predefined demonstration set (criterion 11): at least 3 answerable cases across at least 2 seeded claims, each showing the required passage with a citation link that opens the right passage.
11. **Result checklist (W2-CR13).** For the claim-based cases, the report shows that each panel result:
    - names the document that applies to the claim, with its selection reason;
    - links every shown passage to the exact passage;
    - says a limit, deductible or amount is missing only after the AC5 check in T3, never a guessed figure;
    - shows only policy wording and server labels;
    - contains no decision or recommendation.
12. **Response time.**
    - Retrieval time per case is reported from the offline run.
    - Live query-embedding time (median and slowest) is reported from the evaluation-question embedding calls in the manual ingestion run (T2 AC12).
    - No pass or fail target until the acceptable wait during a call is confirmed (spec section 9).
13. **Evidence levels.** Unit tests, retrieval evaluation and the live ingestion record are reported separately; none stands in for another.

## Technical references

- Inherited cases: [training/evaluation/rag_cases.json](../../training/evaluation/rag_cases.json).
- Week 1 evaluation format: [docs/week-01/evaluation.md](../week-01/evaluation.md).
- New files (proposed): `training/evaluation/policy_cases.json`, `scripts/policy_eval.py`, `docs/week-02/evaluation.md`, `tests/test_policy_eval.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. Evaluation data stays synthetic, and the report never contains question payloads sent out, only the case questions as written.
