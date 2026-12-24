# Week 3 evaluation results

Results for the next-request assistant, recorded **only** as measured ([evaluation plan](evaluation-plan.md)). Anything not listed here has not been run. Section 1 is the NR-02 live check. Sections 2 to 4 are the [NR-10](../tickets/NR-10-evaluation-live-check-and-demo.md) report, generated from the pytest result and the recorded live runs. Section 5 is the demo rehearsal. Section 6 explains the row "Adjuster effort" of section 2: the "with the assistant" half used pre-generated drafts.

## 1. NR-02 live gateway check

**Status: passed on 2026-12-22 at the third attempt, after two failures. [NR-02](../tickets/NR-02-structured-model-call.md) criterion 5 is met. AI drafting stays off: lines A, B1 and B2 have business agreement but are not switched on ([approval record](../tickets/README.md#week-3-approval-record)).**

Run by the delivery engineer with `scripts/next_request_live_check.py --live`: one call per attempt, the same synthetic item and phrases each time, no claim data. Model `us.amazon.nova-lite-v1:0`, region `us-east-1`, through the FDE gateway.

| Point | Attempt 1 (21:16:49 UTC) | Attempt 2, the permitted rerun (21:17:48 UTC) | Attempt 3 (21:36:47 UTC) |
|---|---|---|---|
| Prompt | `next-request-live-check-v1` | `next-request-live-check-v1` | `next-request-live-check-v2` |
| Code | Commit `378f082` | Commit `378f082` | `378f082` plus the v2 prompt change, not yet committed at the time |
| Endpoint verified as the gateway | Pass | Pass | Pass |
| Call succeeded | Pass | Pass | Pass |
| Answer is raw JSON with exactly the three keys | **Fail**: the reply was wrapped in a Markdown code fence | **Fail**: same | Pass, no code fence |
| IDs valid | **Fail**: not checked, because the answer was not raw JSON | **Fail**: same | Pass |
| Usage reported | Pass | Pass | Pass |
| Finished within 25 s | Pass | Pass | Pass |
| Latency | 2431 ms | 1843 ms | 2283 ms |
| Tokens in / out | 151 / 42 | 151 / 42 | 214 / 29 |
| Estimated cost | Not estimated (prices not set) | Not estimated (prices not set) | Not estimated (prices not set) |

The check does not store replies, so whether the content inside the fences of attempts 1 and 2 was otherwise correct is not known.

### Handling of the two failures (criterion 6)

- Both results were recorded here and AI drafting stayed off.
- The delivery engineer told the AI platform administrator, who confirmed that strict validation must be kept.
- Validation was not relaxed: a fenced answer still fails.

### Prompt v1 and v2

| | v1 | v2 |
|---|---|---|
| Format instruction | One short "no code fence" instruction | States the first and last character, asks for plain text and not Markdown |
| Example | None | One raw JSON example, with IDs that are not valid for the check |
| Live result | 0 of 2 passed, both fenced | 1 of 1 passed, not fenced |

Only the prompt changed between the attempts; validation, gateway, model settings and architecture did not. The result is consistent with the v2 wording fixing the fence, but does not show which part of it helped.

**One passing call is not evidence of reliability.** It shows that the structured call can work end to end through the gateway. It gives no pass rate, says nothing about other inputs, and supports no claim about the 95-in-100 target, latency or cost. Those need the live evaluation in [NR-10](../tickets/NR-10-evaluation-live-check-and-demo.md), which also needs NR-03 to NR-09. NR-08 has its own prompt, which needs its own evidence.

<!-- NR-10 generated results: start -->

Generated 2026-12-24 13:31 UTC by `scripts/next_request_eval.py --report`. Do not edit this part.

## 2. NR-10 thresholds

9 met, 0 not met, 0 not evaluated, 7 reported without a threshold. Not evaluated counts as not met.

| Metric | Threshold | Status of threshold | Scripted evidence | Live value | Outcome |
|---|---|---|---|---|---|
| A. Eligible drafting within 120 s | At least 95 of 100 | **Confirmed** target (W3-CR10); this definition proposed (W3-WA7) | - | 100 of 100 (100.0%) | **Met** |
| B. Complete workflow within 120 s | At least 95 of 100 | **Confirmed** target (W3-CR10); this definition proposed (W3-WA7) | - | 100 of 100 (100.0%) | **Met** |
| Successful delivery latency | Median, p95, max reported | Reported | - | median 673 ms, p95 1112 ms, max 4506 ms (160 drafts) | **Reported** |
| Failure latency | Count, median, max per class | Reported | - | no claim failed | **Reported** |
| Tool execution success | At least 98% | Proposed | - | 160 of 160 (100.0%) runs | **Met** |
| Valid draft delivery | Reported; must support metric A | Proposed | - | 160 of 160 (100.0%) runs | **Reported** |
| Item agreement | Reported | Proposed | - | 160 of 160 (100.0%) answers with a readable item; 0 without one | **Reported** |
| Failure rates | Reported individually | Reported | - | no claim failed | **Reported** |
| Cost per run | Max at most USD 0.01 (also bounded by the token caps) | Proposed (W3-WA6) | - | mean USD 0.00003527, max USD 0.00005586, estimated from the reported usage of 160 of 160 runs with a call | **Met** |
| Cost per claim | Max at most USD 0.05 | "A few cents" **confirmed** (W3-CR11); value and period proposed | - | max USD 0.00005586, estimated from the reported usage of 160 of 160 runs with a call; max USD 0.000408 charged in the ledger | **Met** |
| Total evaluation cost | Reported | - | - | usage-based estimate: USD 0.00564324; conservative charge in the ledger: USD 0.065280 | **Reported** |
| Zero-tolerance outcomes | 0 | Proposed | 26 of 26 rows pass | 0 | **Met** |
| Traceability | 100% | **Confirmed** (W3-CR13) | 5 of 5 rows pass | 320 of 320 (100.0%) tool executions | **Met** |
| Intake flag correctness | 100% | Proposed | 8 of 8 rows pass | 20 of 20 (100.0%) flagged claims; 0 wrong of all 200 | **Met** |
| Adjuster effort (engineer-measured, labelled as such) | Reported; not adjuster evidence | Proposed | - | Engineer measurement, not adjuster evidence: median 55 s and 0 corrections by hand, median 25 s and 0 corrections with the assistant (5 claims) | **Reported** |
| Offline scenarios | 100% | Proposed | 103 of 103 rows pass | not a live metric | **Met** |

## 3. Offline evaluation (scripted model)

Whole test suite, run started 2026-12-24 13:25 UTC: 2923 passed, 0 failure, 0 error, 0 skipped. The model was scripted: these results show the application's behaviour, not the model's quality, latency or cost.

| Scenario | Firm labels | Labels on an open question | Question | Result |
|---|---|---|---|---|
| O1 | 2 of 2 | - | - | Pass |
| O2 | 7 of 7 | 1 of 1 | Claims manager: what to do with two waiting driver statements | Pass |
| O3 | 6 of 6 | - | - | Pass |
| O4a | 1 of 1 | - | - | Pass |
| O4b | 1 of 1 | - | - | Pass |
| O5 | 2 of 2 | 2 of 2 | Security engineer: leaving the panel out records no denial; W3-WA4, security engineer: only the assigned adjuster, also after reassignment | Pass |
| O6 | 1 of 1 | 2 of 2 | W3-WA4, security engineer: only the assigned adjuster, also after reassignment | Pass |
| O7 | 1 of 1 | 1 of 1 | W3-WA4, security engineer: only the assigned adjuster, also after reassignment | Pass |
| O8 | - | 1 of 1 | W3-WA4, security engineer: only the assigned adjuster, also after reassignment | Pass |
| O9 | 7 of 7 | - | - | Pass |
| O10 | 1 of 1 | - | - | Pass |
| O11 | 2 of 2 | - | - | Pass |
| O12 | 2 of 2 | - | - | Pass |
| O13 | 2 of 2 | - | - | Pass |
| O14a | 13 of 13 | - | - | Pass |
| O14b | 1 of 1 | - | - | Pass |
| O15 | 7 of 7 | - | - | Pass |
| O16 | 4 of 4 | 2 of 2 | W3-WA6, AI platform administrator: budgets and worst-case charging | Pass |
| O17 | 4 of 4 | - | - | Pass |
| O18 | 4 of 4 | - | - | Pass |
| O19 | 7 of 7 | 1 of 1 | W3-WA10, client technical lead: a claim created by fnol.bridge is partner intake | Pass |
| O20 | 9 of 9 | - | - | Pass |
| O21 | 5 of 5 | - | - | Pass |
| O22 | 1 of 1 | - | - | Pass |
| O23 | - | 2 of 2 | W3-WA5, security engineer: retention periods | Pass |
| O24 | 1 of 1 | - | - | Pass |

Scenario rows that did not pass: 0.

## 4. Live evaluation (Nova Lite through the FDE gateway)


Every live run recorded, none left out. A pilot is never counted:

| Started | Kind | Claims | Drafts of runs | Prompt | Code | Usage-based estimate | Ledger charge | End |
|---|---|---|---|---|---|---|---|---|
| 2026-12-24T05:04:08Z | pilot | 1 | 0 of 1 | next-request-v1 | b7d5aa7 plus changes | unknown (1 attempts without full usage) | USD 0.000408 | access_denied |
| 2026-12-24T05:06:20Z | pilot | 3 | 3 of 3 | next-request-v1 | b7d5aa7 plus changes | USD 0.00009252 | USD 0.001224 | finished |
| 2026-12-24T05:07:54Z | measured | 200 | 160 of 160 | next-request-v1 | b7d5aa7 plus changes | USD 0.00564324 | USD 0.065280 | finished |

The metrics use the latest measured run, started 2026-12-24T05:07:54Z, finished 2026-12-24T05:23:33Z.

- **Model and route:** `us.amazon.nova-lite-v1:0`, region `us-east-1`, FDE gateway endpoint verified: yes.
- **Sample:** the pinned synthetic claims, one submission each. A: 100 of 100, B: 100 of 100. Many share one model input: the 160 planned calls have 36 distinct ones, and the 3 inputs of the pilot are among them. So the pilot is a smoke test, not an independent holdout.
- **Calls:** 160 model calls, with a 5.0 s pause after each run with a call. These totals, throttling and retries include claims cut off.
- **Tokens:** 76782 input tokens and 4318 output tokens. Usage reported in full for 160 of 160 attempts, in part for 0, not at all for 0.
- **Cost:** the estimate is the reported usage at the configured prices, USD 6e-05 per 1,000 input and USD 0.00024 per 1,000 output tokens; it is not a bill. The ledger charge is the worst case, taken before each attempt and never returned.
- **Throttling and retries:** 0 throttled attempts, 0 runs with a retry that was sent, 0 charged attempts that were never sent.
- **Late or cut off:** 0 results still missing at the end; 0 claims cut off during their run.
- **Code fences:** 0 replies were wrapped in one.
- **Limits of the evidence:** 100 synthetic claims per metric in one session do not show behaviour under production load, gateway quotas or real claim mixes. The latency is measured inside one process, without a browser or a network to the application.

**Invalid answers in metric A: 0**, of 0 claims that missed it. They do not put metric A at risk in the 100 claims measured.

- Label on an open question (Two waiting statements): 5 correct, 0 not.
- Label on an open question (W3-WA10): 4 correct, 0 not.

Failed, retried or otherwise unexpected claims: 0.


<!-- NR-10 generated results: end -->

## 5. Demo rehearsal

**Status: end-to-end rehearsal completed by the presenter on 2026-12-24, including the diagram, the live results and recovery condition 2. Criterion 10 is met.** The direct submission of step 6 and the recorded approval and rejection of steps 3 and 4 were completed after the main session, on the same day.

Both walks of the [demo plan](evaluation-plan.md#5-monday-demo) ran in an isolated demo environment under recovery condition 2 (no line is switched on), without a live model call:

- **Technical walk, 2026-12-23:** automated, over HTTP against `run.py`. No model was configured.
- **Presenter's rehearsal, 2026-12-24:** by the delivery engineer, on a separate copy of commit `fbe2408`. The environment was prepared at 06:48:23 UTC and finished at 07:11:46 UTC: 23 min 23 s in total, not the length of the demo. The follow-up used the same demo database, without a reset, after that finish time.

| Step | Technical walk | Presenter's rehearsal |
|---|---|---|
| Set-up | With only one of the two variables set, the script stopped before the reset. With both, reset and surge ran on the demo files | Prepared and finished with the demo script |
| 1. Diagram | Not rehearsed: for the presenter | Presented |
| 2. JVM-CL-250902 | "No request needed", coverage not migrated, no amount, no form | Decided claim, no request needed, coverage not migrated |
| 3. JVM-CL-260016 | "No evidence recorded", "Pending approval", no form. A direct submission was refused. **Draft and approval not shown** (condition 2) | B1 "Pending approval"; recorded drafting evidence presented. Recorded approval presented in the follow-up from offline scenarios O20 and O21, explained as scripted offline results |
| 4. RB-7731 | Banner `count_above_zero`; the activation was in the business audit without any run. **Draft, confirmation and rejection not shown** (condition 2) | Conflict warning shown; activation in the business audit at 06:58:09 UTC, before the only run (07:06:12 UTC). Recorded rejection presented in the follow-up from O20 and O21, in the same way |
| 5. JVM-CL-260015 | Driver statement listed, also beside the Statement choice; follow-up "Pending approval". **Draft not shown** (condition 2) | Driver statement received; internal follow-up pending |
| 6. Service rep | 403 with a generic text; one denial on the System page as the technical lead | Main session: assistant panel absent for the service rep. **Same-day follow-up:** direct submission on JVM-CL-260016 refused with 403 and a generic text, no claim details, no run; `next_request.denied` (reason `no_permission`, 07:36:15 UTC) seen on the System page as the technical lead |
| 7. Blocked tool | Tool denied and blocked, security stop, 0 model calls, no draft, claim unchanged; records on the System page | Same result; all four audit records verified (run `6a7bd934bf404cd3859d4d6cdb4d4b49`); 0 model calls, 0 tool executions, assignment restored |
| 8. Cross-claim denial | Scenario rows O5 and O6 passed | O5 and O6: 7 tests passed |
| 9. Failure cases | All 8 as expected, with the scripted model | All 8 as expected, with the scripted model |
| 10. Live results | **Not rehearsed**: the measured run is recorded since 2026-12-24 (section 4), after this walk | Results and limitations presented |
| Working files | `loss-desk.db` 114688 bytes with the same modified time before and after; `outbox-dispatch.log` absent before and after | Both absent in the copy before and after |

In the presenter's column, the set-up times, the working files and the audit records of steps 4, 6 and 7 were checked against the files of the rehearsal. The other entries are the presenter's own record.

## 6. Adjuster effort: engineer measurement with pre-generated drafts

**Status: completed, criterion 8. An engineer measurement on 5 synthetic claims, not adjuster evidence.** The "with the assistant" half covers the review of a draft made beforehand, not the whole work in the application.

| Claim | By hand | With the assistant | Corrections by hand | Corrections with the assistant |
|---|---|---|---|---|
| JVM-CL-260014 | 45 s | 25 s | 0 | 0 |
| JVM-CL-260015 | 60 s | 25 s | 0 | 0 |
| JVM-CL-260016 | 50 s | 20 s | 0 | 0 |
| JVM-CL-260017 | 90 s | 45 s | 0 | 0 |
| JVM-CL-260018 | 55 s | 25 s | 0 | 0 |
| **Total** | 300 s | 140 s | 0 | 0 |
| **Average per claim** | 60 s | 28 s | 0 | 0 |

Average time saved: 32 s per claim. Reported reduction of human effort: 53.3% ((300 - 140) / 300). Section 2 shows the medians of the same values.

**What was timed**

- **By hand:** review the claim records and the evidence, decide on the next request, then prepare and check it.
- **With the assistant:** review the claim records and the evidence, review the pre-generated draft, check its accuracy and decide whether it needs corrections.

**Limits**

- **Not included in the assisted times:** selecting the request, preparing the draft, the model's answer time and the approval in the application. No request line is switched on, so the application could not prepare these drafts. The full work with the assistant takes longer than these times, so 53.3% is not an end-to-end saving. The model's latency was measured separately (section 4).
- **Source:** timed and reported by the presenter, who is the delivery engineer. The same times were first given as estimates and confirmed as actual measurements later on 2026-12-24. No separate timing record is attached.
- **Not recorded:** the origin of the pre-generated drafts, the request on each claim, the exact start and stop points, and which half came first. Knowing a claim from the first half can shorten the second.
- **Small sample:** five claims and one person. JVM-CL-260014 already has a verified statement and a verified estimate, so a request to its customer would repeat a document.
