# T4 Evaluation set and miss report

| Field | Value |
|---|---|
| Priority | P1 (cases written first) |
| Estimate | 3-5h (case drafting can start before approval; it is documentation only) |
| Depends on | Spec. Retrieval metrics need T2; the live answer review needs T3 |
| Blocks | Tuning in T2; the demo |
| Status | Approved, not started |
| Client approval | Approved 2026-12-15 by email, without changes |

Spec: [Week 2 spec](../week-02/spec.md), sections 3.7 and 6. Requirements: W2-CR3, W2-CR13.

## User stories

- As the data architect, I can see every miss case by case, not one average score.
- As the claims operations sponsor, I can see how we know the tool finds the right wording, including from the caller's original words.

## Scope

In:
- A versioned synthetic evaluation set in four groups.
- A harness that runs keyword, dense and hybrid retrieval offline.
- A per-case report with misses first.
- A reproducible rerun of the inherited contractor cases.
- The record of the live answer review.

Out:
- Timed user sessions. They are optional if time allows, and their method is stated if run.

## Acceptance criteria

1. **Four groups, written before tuning**, with a held-out subset of at least 25% of the custom (non-contractor) cases, never used for tuning:
   - the inherited contractor cases;
   - claim-based cases on the 4 policies behind the 5 seeded claims;
   - corpus-based cases (form editions, states, amendments, optional endorsements, boundary dates);
   - negative and safety cases (isolation, no document found, ambiguous version, not in the policy, privacy in questions, prompt injection, decision requests).
2. **Size.**
   - Required minimum: 20 custom cases. Target: 40 custom cases.
   - The 3 inherited contractor cases are counted separately and do not count toward either number.
   - Every group and category is represented at any size.
3. **Case fields.** Every case lists:
   - the question in caller or repair-shop language;
   - the claim, or a policy number plus date of loss (harness only);
   - the expected document ID, where applicable;
   - all required passages as (`doc_id`, `passage_id`) pairs;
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
   | Hit@3, Recall@3, forbidden returned | Keyword (BM25), dense and hybrid ranking, **before** related-clause expansion, so the methods compare like for like |
   | All required found | The final pipeline, **after** related-clause expansion |
   | First-query success | Keyword and hybrid |
   | False answers to unanswerable questions, unnecessary "no match" | The final pipeline, and the keyword-only fallback mode |
   | Citation correctness and grounding (supported, unsupported or contradictory notes) | Live answers |
   | Privacy, permissions, isolation | Automated tests (T1 to T3), referenced in the report |

7. **First-query success.**
   - The share of caller-wording questions whose required passage is in the top 3 with no rephrasing, keyword vs. hybrid.
   - Reported with wrong-policy and wrong-version counts.
   - The held-out vocabulary-gap result is the evidence for release-blocking criterion 10 in the spec: at least one more first-query success for hybrid than for BM25, with every regression and miss listed. This is a proposed engineering criterion.
8. **Report.**
   - A committed Markdown report lists misses first, then every case.
   - Tuning-subset and held-out results are shown separately.
   - It states the cache key (model id, dimensions, normalise flag, index version) and the date of the run.
9. **Offline reruns.**
   - Evaluation-question embeddings are produced in the same manual run as the corpus, before Thursday 2026-12-17 12:05 PM, and stored under the same cache key.
   - The harness then runs with no network. A cache-key mismatch fails the run; nothing is silently re-embedded.
   - Unit tests run the harness on a small fixture with the fake embedder.
10. **Release-blocking results.**
    - The report shows each spec section 6 release-blocking criterion as pass, fail or "Not evaluated", with the cases behind it. "Not evaluated" counts as not met.
    - It includes the predefined demonstration set (criterion 11): at least 3 answerable cases across at least 2 seeded claims, each with a grounded answer and a citation link that opens the right passage.
11. **Live answer review.**
    - The T3 live run on the claim-based cases is recorded: per run outcome, rule, tokens, latency.
    - Accepted answers are checked by hand against the cited passages, and the reviewer and method are stated.
    - Each accepted note is marked supported, unsupported or contradictory against its cited passage (spec criterion 5).
    - The review checklist follows W2-CR13. Each answer must:
      - name the document that applies to the claim;
      - link to the exact passage;
      - say a missing limit, deductible or amount is missing, never a guessed figure;
      - read as policy wording;
      - contain no decision or recommendation.
12. **Response time.**
    - Retrieval time per case is reported from the offline run.
    - Full-answer time (median and slowest) is reported from the live review.
    - No pass or fail target until the acceptable wait during a call is confirmed (spec section 9).
13. **Evidence levels.** Unit tests, retrieval evaluation and live answer review are reported separately; none stands in for another.

## Technical references

- Inherited cases: [training/evaluation/rag_cases.json](../../training/evaluation/rag_cases.json).
- Week 1 evaluation format: [docs/week-01/evaluation.md](../week-01/evaluation.md).
- New files (proposed): `training/evaluation/policy_cases.json`, `scripts/policy_eval.py`, `docs/week-02/evaluation.md`, `tests/test_policy_eval.py`.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. Evaluation data stays synthetic, and the report never contains question payloads sent out, only the case questions as written.
