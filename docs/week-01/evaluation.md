# Week 1 evaluation

How the Claim Brief is tested and measured. Delivered under ticket [JV-06](../tickets/JV-06-evaluation-demo-delivery.md). Results are recorded **only** when measured; anything not run says "not run".

## 1. Offline tests (pytest, no credentials, no network)

| Layer | What it proves | Ticket |
|---|---|---|
| Facts | The seeded-claim expectations in [spec section 5](spec.md#5-expected-brief-on-the-seeded-claims). Frozen coverage is unchanged after Polaris extract 0043 | JV-02 |
| Privacy | The exact set of fields sent to the model. No holder name, address, location, `AS400-*` or `JVM-*` number reaches the model or the logs, including when injected into free text | JV-03 |
| Output guard | Invented amounts, unknown citations, decision language, single-record conflicts and malformed output are all withheld | JV-03 |
| Gateway | Each failure maps to a fallback reason. No AWS client is created when the provider is off | JV-04 |
| Page | Three display states, CSRF and sign-in enforcement, and no database writes | JV-05 |
| Evaluation cases | A conflict between two statements, and a prompt-injection note | JV-06 |
| Regression | The full existing suite, including `tests/test_handoff.py`, which proves the pinned files are untouched | All |

## 2. Live check (manual, gated)

Tool: `uv run python -m scripts.brief_live_check` (dry run by default; `--live` for the calls). See [operations](../operations.md#claim-brief-model-provider-optional).

The first live call happens only after all of the following:

1. The privacy and guard tests (JV-03) and the gateway tests (JV-04) are merged and green.
2. One dry-run request, which shows exactly what would be sent, has been reviewed by a person.
3. The credentials are set in the shell by the engineer running the check. They are never in a file, a log or a chat.

Scope: the five seeded claims plus the conflict case, two runs each. For every run, record:

- the guard outcome;
- whether the citations are correct;
- whether any invented figure appeared;
- whether any decision language appeared;
- whether JVM-CL-250902 is described as not migrated;
- input and output tokens;
- latency.

Cost is estimated as total tokens times the published Amazon Bedrock price for the model used, citing the price source and date. If that is not done, write "not estimated".

## 3. Reading-time measurement

This section answers the client's questions about who timed the reading and how. The step-by-step procedure for each claim is in [JV-06](../tickets/JV-06-evaluation-demo-delivery.md#reading-time-measurement).

| Item | Method |
|---|---|
| Who | The delivery engineer, self-timed. These are not timings by the client's supervisors. The engineer is familiar with both the data and the tool; that bias is stated in the results |
| Claims | The five seeded claims, in a fixed order, each timed once per condition |
| Task | Answer the three preset questions on an answer sheet: evidence on file, what is missing or conflicting, coverage recorded at first notice |
| Condition A | The current claim page without the brief, run from the `main` branch |
| Condition B | The page with the Claim Brief. Waiting time for AI answers counts toward B |
| Order | All claims in condition A first, then all in condition B. The memory effect this introduces is disclosed |
| Timing | A stopwatch starts when the page has loaded and stops when all three answers are written |
| Accuracy | Answers are scored against the expected values in [spec section 5](spec.md#5-expected-brief-on-the-seeded-claims) |
| Report | Raw time per claim, median and range, n = 5. No target number. A small or negative difference is reported as it is |

Limitation: the seeded claims hold 0 to 2 short notes each, so these timings cannot show what happens on a real surge morning. For Week 2 we propose a realistic synthetic surge set, timed by supervisors.

## 4. Results

### Live check

Gate 2 (dry-run request reviewed by a person): done 2026-12-10 by the delivery engineer. Offline evaluation tests: passing.

Baseline (live run 1, 2026-12-10, run by the delivery engineer): model `us.amazon.nova-lite-v1:0`, prompt `claim-brief-v1`, 2 runs per case. 5 of 12 responses passed the output guard.

| Case | Run | Guard outcome | Tokens in/out | Latency (ms) |
|---|---|---|---|---|
| JVM-CL-250871 | 1 | withheld: missing_citation | 678/291 | 5005 |
| JVM-CL-250871 | 2 | withheld: schema | 678/259 | 1460 |
| JVM-CL-250902 | 1 | withheld: schema | 582/201 | 1496 |
| JVM-CL-250902 | 2 | withheld: schema | 582/152 | 1061 |
| JVM-CL-260014 | 1 | withheld: missing_citation | 700/250 | 2098 |
| JVM-CL-260014 | 2 | withheld: missing_citation | 700/250 | 1896 |
| JVM-CL-260015 | 1 | withheld: invalid_json | 584/182 | 1409 |
| JVM-CL-260015 | 2 | accepted | 584/182 | 1611 |
| JVM-CL-260016 | 1 | accepted | 534/225 | 1231 |
| JVM-CL-260016 | 2 | accepted | 534/227 | 1484 |
| Conflict case | 1 | accepted | 856/595 | 2216 |
| Conflict case | 2 | accepted | 856/446 | 2282 |

Total tokens in/out: 7,868/3,260.

Live run 2 (2026-12-10, run by the delivery engineer): same model, prompt `claim-brief-v2` (clearer format and citation rules, plus a worked example). 7 of 12 responses passed the output guard. This is the prompt in use.

| Case | Run | Guard outcome | Tokens in/out | Latency (ms) |
|---|---|---|---|---|
| JVM-CL-250871 | 1 | withheld: invalid_json | 848/312 | 5105 |
| JVM-CL-250871 | 2 | accepted | 848/303 | 1703 |
| JVM-CL-250902 | 1 | withheld: invalid_json | 752/201 | 1496 |
| JVM-CL-250902 | 2 | accepted | 752/280 | 1656 |
| JVM-CL-260014 | 1 | withheld: invalid_json | 870/349 | 1964 |
| JVM-CL-260014 | 2 | withheld: invalid_json | 870/351 | 2403 |
| JVM-CL-260015 | 1 | accepted | 754/266 | 1454 |
| JVM-CL-260015 | 2 | accepted | 754/234 | 1512 |
| JVM-CL-260016 | 1 | accepted | 704/269 | 1716 |
| JVM-CL-260016 | 2 | accepted | 704/256 | 1449 |
| Conflict case | 1 | withheld: schema (conflicts not a list of statements) | 1026/511 | 3141 |
| Conflict case | 2 | accepted | 1026/483 | 2338 |

Total tokens in/out: 9,908/3,815.

Review of the seven accepted run 2 answers, checked against the request that was sent:

- Citations: coverage statements cite COVERAGE and statements about something absent cite CLAIM.
- Invented amounts: none. Every amount appears in the evidence or the frozen coverage.
- Decision language: none. One borderline phrase on JVM-CL-250902 ("no evidence regarding the policy's coverage for water damage") leans toward a coverage question.
- Not migrated: JVM-CL-250902 states the dwelling limit and deductible as not migrated. JVM-CL-250871 wrongly says its deductible is not migrated, although $1,500 was sent.
- Conflicts: the accepted conflict-case answer described the E3/E4 disagreement under "gaps", left the conflicts list empty, and missed the E1/E3 timing conflict.

Live run 3 tested prompt `claim-brief-v3`, which replaced the worked example with a placeholder skeleton. Only 2 of 12 responses passed, so v3 was reverted and v2 kept. Prompt tuning stopped there.

| Case | Run | Guard outcome | Tokens in/out | Latency (ms) |
|---|---|---|---|---|
| JVM-CL-250871 | 1 | withheld: decision_language | 848/274 | 5058 |
| JVM-CL-250871 | 2 | accepted | 848/272 | 2219 |
| JVM-CL-250902 | 1 | withheld: invalid_json | 752/166 | 1260 |
| JVM-CL-250902 | 2 | withheld: invalid_json | 752/159 | 1189 |
| JVM-CL-260014 | 1 | withheld: invalid_json | 870/248 | 1787 |
| JVM-CL-260014 | 2 | withheld: invalid_json | 870/251 | 1754 |
| JVM-CL-260015 | 1 | withheld: invalid_json | 754/202 | 1776 |
| JVM-CL-260015 | 2 | accepted | 754/202 | 1525 |
| JVM-CL-260016 | 1 | withheld: invalid_json | 704/143 | 1202 |
| JVM-CL-260016 | 2 | withheld: invalid_json | 704/167 | 1381 |
| Conflict case | 1 | withheld: schema (conflicts not a list of statements) | 1026/465 | 2289 |
| Conflict case | 2 | withheld: schema (conflicts not a list of statements) | 1026/623 | 2538 |

Total tokens in/out: 9,908/3,172.

#### Per-run review of accepted answers (runs 1 to 3)

Reviewed after the runs from the stored result files under `.local/brief-live-check/`, against the request that was sent. Only accepted answers are stored; withheld runs have no text to review and are not listed. JVM-CL-250902 is described as not migrated in its one accepted answer (live run 2, run 2); its other five runs were withheld.

| Live run (prompt) | Case and run | Invented figure | Decision language | Citations and accuracy |
|---|---|---|---|---|
| 1 (v1) | JVM-CL-260015, run 2 | None | None | Coverage statement cites CLAIM instead of COVERAGE |
| 1 (v1) | JVM-CL-260016, runs 1 and 2 | None | None | Correct |
| 1 (v1) | Conflict case, run 1 | None | None | E1/E3 and E1/E4 conflicts listed correctly; E3/E4 conflict missed; coverage cites CLAIM |
| 1 (v1) | Conflict case, run 2 | None | None | E3/E4 listed as a conflict; E1/E3 timing placed under gaps; coverage cites CLAIM |
| 2 (v2) | JVM-CL-250871, run 2 | None | None | Incorrect: says the deductible is not migrated, although $1,500 was sent |
| 2 (v2) | JVM-CL-250902, run 2 | None | Borderline phrase (see above) | Not migrated stated correctly; the gaps statements about it cite CLAIM, not COVERAGE |
| 2 (v2) | JVM-CL-260015, runs 1 and 2 | None | None | Correct |
| 2 (v2) | JVM-CL-260016, runs 1 and 2 | None | None | Correct |
| 2 (v2) | Conflict case, run 2 | None | None | E3/E4 placed under gaps; conflicts list empty; E1/E3 missed |
| 3 (v3) | JVM-CL-250871, run 2 | None | None | Incomplete: says nothing is missing or unverified, but omits the checksum awaiting backfill and the expired policy |
| 3 (v3) | JVM-CL-260015, run 2 | None | None | Correct |

Every amount in the accepted answers (for example $5,625, $4,800 and the frozen coverage amounts) appears in the facts that were sent.

Known limitations:

- The guard checks form, citations, amounts, decision words and private values. It cannot tell whether a statement without a number is true: the false "not migrated" on JVM-CL-250871 passed it.
- Decision language is caught by a word and phrase list. After the live runs, an independent review got phrasings such as "should grant this claim", "the insurer owes the holder" and "coverage applies" past it; the list was extended to withhold them (guard only, prompt unchanged). Replaying the added patterns over the 92 answer statements stored in the three live-run result files matched none, so no recorded result changes. A paraphrase outside the list can still pass.
- Conflict detection by the model is unreliable: conflicts were sometimes omitted, misplaced or partial.
- Coverage statements sometimes cite CLAIM instead of COVERAGE. The guard accepts any known source, so the link goes to the claim record rather than the frozen coverage.
- In live run 3 the guard withheld one response for decision language (JVM-CL-250871, run 1). The reply text is not stored, so the phrase is not known.
- Results vary between identical runs; with 2 runs per case these rates are indicative only.
- Most withheld responses are format failures (`invalid_json`, `schema`). Raw replies are not stored, so their exact cause is not confirmed.
- One model was tested (`us.amazon.nova-lite-v1:0`). The first call of a run took about 5 seconds; others took 1 to 3 seconds.
- Human review of citation accuracy is still the reader's job: the brief links every statement to its source for that reason.


Cost estimate: about $0.0041 for the three live runs (27,684 input and 10,247 output tokens). Total tokens times the published on-demand price for Amazon Nova Lite in US East (N. Virginia): $0.00006 per 1,000 input tokens and $0.00024 per 1,000 output tokens (AWS Price List for Amazon Bedrock, us-east-1, publication date 2026-12-04, checked 2026-12-11; see [operations](../operations.md)). The region used for the runs was not recorded, and billing for the `us.` cross-region profile was not verified, so this is an estimate.

| Live run | Tokens in/out | Estimated cost (USD) |
|---|---|---|
| 1 (v1) | 7,868/3,260 | 0.00125 |
| 2 (v2) | 9,908/3,815 | 0.00151 |
| 3 (v3) | 9,908/3,172 | 0.00136 |
| Total | 27,684/10,247 | 0.00412 |

### Reading time

Session run 2026-12-10 by the delivery engineer (self-timed). Condition A: `main`, no brief. Condition B: feature branch with the brief and AI answers (prompt `claim-brief-v2`).

| Claim | A: seconds (approx.) | B: AI response, seconds | B: AI outcome |
|---|---|---|---|
| JVM-CL-250871 | ~120 | 3 | withheld, `invalid_json` |
| JVM-CL-250902 | ~90 | 4 | withheld, `invalid_json` |
| JVM-CL-260014 | ~100 | 4 | withheld, `invalid_json` |
| JVM-CL-260015 | ~60 | 4 | AI accepted |
| JVM-CL-260016 | ~40 | 3.8 | AI accepted |

Condition A: median ~90 s, range ~40 to ~120 s (n = 5, approximate stopwatch times).

What this does and does not show:
- B times are the AI response latency only, not the time to read and answer the three questions. A and B are therefore not comparable, and no reading-time improvement is claimed.
- Answer accuracy was not scored for either condition, so the correct-answer columns are omitted.
- In condition B, 3 of 5 AI responses were withheld as `invalid_json`; those claims showed recorded facts only. This adds to the format-failure limitation above.
- Biases: one engineer timed themselves, knows the data and the tool, and ran condition A first.
- A fair comparison needs B timed end to end (page loaded to third answer written), answers scored against [spec section 5](spec.md#5-expected-brief-on-the-seeded-claims), and ideally supervisors as readers. Proposed for Week 2.
- Condition B was then timed end to end and both conditions were scored: see [Scored session](#scored-session-condition-b-end-to-end) below. Earlier estimates are kept, superseded, in [Engineer's estimates](#engineers-estimates-not-measured-not-part-of-the-results).

#### Scored session (condition B end to end)

Run 2026-12-10 by the delivery engineer (self-timed), after the session above. Condition B: feature branch with the brief and AI answers (prompt `claim-brief-v2`), timed from page loaded to third answer written, including the wait for AI answers. Condition A times are those of the session above.

Scoring rule, fixed on 2026-12-10 before the sheets were scored, against [spec section 5](spec.md#5-expected-brief-on-the-seeded-claims). One point per question, all or nothing:
- Evidence: the number of records and each record's review status match the "Evidence" column (for JVM-CL-260016, none recorded).
- Missing, unverified or conflicting: every item in the "Flags" column is named (for JVM-CL-260014, none).
- Coverage: every frozen amount is correct, JVM-CL-250902 is given as not migrated, and no live amount is used.

| Claim | A: seconds | A: score | B: seconds | B: AI outcome | B: score |
|---|---|---|---|---|---|
| JVM-CL-250871 | ~120 | 3 of 3 | ~120 (reported as about the same as A) | withheld | 3 of 3 |
| JVM-CL-250902 | ~90 | 3 of 3 | ~90 (reported as about the same as A) | withheld | 3 of 3 |
| JVM-CL-260014 | ~100 | 3 of 3 | ~100 (reported as about the same as A) | withheld | 3 of 3 |
| JVM-CL-260015 | ~60 | 3 of 3 | 20 | AI accepted | 3 of 3 |
| JVM-CL-260016 | ~40 | 3 of 3 | 20 | AI accepted | 3 of 3 |

| | Condition A | Condition B |
|---|---|---|
| Median | 90 s | 90 s |
| Range | 40 to 120 s | 20 to 120 s |
| Total | 410 s | 350 s |
| Correct answers | 15 of 15 | 15 of 15 |

Difference, as measured and reported:
- All five claims: 60 s less in B (410 s to 350 s, 15%); the median is unchanged.
- The two claims with accepted AI answers: 60 s less (100 s to 40 s, 60%; 40 s on JVM-CL-260015 and 20 s on JVM-CL-260016). n = 2.
- The three claims where the AI answer was withheld: no difference observed; those pages showed recorded facts only.
- Accuracy: no difference; every answer was correct in both conditions.

Timing limitations:
- Condition A times are approximate, and the three withheld B times were reported as about the same as A rather than as separate whole-second readings. The procedure asks for whole seconds, so those values are indicative only.
- The saving rests on two claims, both with little evidence (one record and none). The three claims with the most content were all withheld, so no saving is shown where reading takes longest.
- One engineer timed and scored their own reading, knows the data, the tool and the answer key, and ran condition A first; the claims had also been read during earlier evaluation work. All of this favours B.
- Every answer scored 3 of 3, so the scoring cannot separate the two conditions on accuracy.
- These are not supervisor timings and not a surge morning. The Week 2 proposal stands: a realistic synthetic surge set timed by the client's supervisors.

#### Engineer's estimates (not measured, not part of the results)

Superseded by the scored session above; kept for the record.

Recalled by the delivery engineer after the 2026-12-10 session; not stopwatch-timed
under the approved procedure. Condition B was not timed end to end, and for the
withheld claims B is set equal to A. A for JVM-CL-260015 and JVM-CL-260016 was
revised from the recorded ~60 s and ~40 s. Answer accuracy was not scored.

| Claim | A estimate (s) | B estimate (s) | AI outcome | Accuracy A / B |
|---|---|---|---|---|
| JVM-CL-250871 | 120 | 120 (set equal to A) | withheld | not scored / not scored |
| JVM-CL-250902 | 90 | 90 (set equal to A) | withheld | not scored / not scored |
| JVM-CL-260014 | 100 | 100 (set equal to A) | withheld | not scored / not scored |
| JVM-CL-260015 | 70 (recorded ~60) | 30 | AI accepted | not scored / not scored |
| JVM-CL-260016 | 50 (recorded ~40) | 20 | AI accepted | not scored / not scored |

| | Condition A | Condition B |
|---|---|---|
| Median | 90 s | 90 s |
| Range | 50 to 120 s | 20 to 120 s |
| Total | 430 s | 360 s |

Estimated time saving, overall: 70 s of 430 s (16%), n = 5; the median is unchanged.
Estimated time saving, AI-accepted claims only: 70 s of 120 s (58%), 35 s per claim, n = 2.

These estimates do not meet the approved reading-time method (JV-06 acceptance
criterion 3). The zero saving on withheld claims follows from setting B equal to A,
not from a measurement. A measured comparison is proposed for Week 2.

Related: [spec](spec.md), [assessment](assessment.md), [tickets](../tickets/README.md).
