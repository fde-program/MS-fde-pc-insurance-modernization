# NR-10 Evaluation, live check and Monday demo

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 4.5-6h, plus a manual live evaluation (about 30-60 min) |
| Depends on | NR-02 to NR-09 (labels and scenario cases can be written earlier) |
| Blocks | Delivery pull request |
| Status | Built, not merged. Live evaluation done on 2026-12-24 ([results](../week-03/evaluation.md)). End-to-end rehearsal completed on 2026-12-24 (criterion 10, [record](../week-03/evaluation.md#5-demo-rehearsal)). Effort comparison completed on 2026-12-24 with pre-generated drafts (criterion 8, [results and limits](../week-03/evaluation.md#6-adjuster-effort-engineer-measurement-with-pre-generated-drafts)). Final independent review passed |
| Client approval | Approved 2026-12-22 on the program platform (claims manager) |

Requirements: W3-CR10, W3-CR11, W3-CR13, W3-CR20, W3-CR21. Design: [evaluation plan](../week-03/evaluation-plan.md).

## Who it helps and what changes

- **Claims operations director:** a demo on real claims, including an overnight partner claim, and results with every failure listed.
- **AI platform administrator:** measured latency (successes and failures separately), tool success and cost per run and per claim against the agreed targets, with the sample's limits stated.
- **Program reviewers:** one report linking each requirement to its evidence.

## Scope

In: the shared scenario table and synthetic claim builders in `tests/` (started with NR-04 and extended by each ticket; the offline evaluation is the pytest run over it); `scripts/next_request_eval.py` for the live evaluation only, reusing the same builders and labels in a temporary database; `scripts/next_request_demo.py` (a tool blocked by the server after a reassignment, and the failure cases, reusing the scripted fake gateway); `docs/week-03/evaluation.md` with results; the isolated demo environment (database and outbox ledger); the demo rehearsal.

Out: production load testing; changes to thresholds without the owner's agreement.

## Acceptance criteria

1. Expected outcomes are written from the decision table before any run; labels that depend on an open question are marked.
2. Offline: every scenario O1 to O24 in the [evaluation plan](../week-03/evaluation-plan.md#2-offline-scenario-matrix) is a row in the shared table, runs under pytest and is reported individually by scenario ID. There is no separate offline harness.
3. Live: 100 synthetic claims for metric A and 100 in the mixed sample for metric B, one run each, paced, with a USD 1.00 stop; dry run by default; the NR-02 live gateway check passed first.
4. The report gives, separately: metrics A and B; latency for successful deliveries (median, p95, max); latency per failure class (count, median, max); tool execution success; valid draft rate; item agreement; failure rates per code; actual cost per run (mean, max), per claim, and total, plus the ledger's conservative charge; zero-tolerance outcomes; traceability; intake flag correctness.
5. Each threshold in [section 4](../week-03/evaluation-plan.md#4-metrics-and-thresholds) is reported as met, not met or not evaluated, with its status (confirmed or proposed). Nothing is called met without measurement.
6. The report discloses date, model, region, gateway, sample, throttling seen, and that the sample does not show production load or quotas.
7. If invalid answers put metric A at risk, the report says so; a repair call is then proposed as a separate change, not added here.
8. The engineer-measured adjuster-effort comparison (5 claims) is labelled as an engineer measurement.
9. The demo sets **both** `LOSS_DESK_DB=.local/week3-demo.db` and `LOSS_DESK_OUTBOX_LEDGER=.local/week3-demo-outbox.log` for the reset, the surge, the app and the demo script, because `reset_db` deletes both files. The resolved paths are checked before the reset, and the rehearsal records that the working database and the working outbox ledger are unchanged (same size and modified time before and after). The demo script leaves its audit records for the System page.
10. The demo plan in [section 5](../week-03/evaluation-plan.md#5-monday-demo) is rehearsed once end to end, including the recovery condition that applies.

## Failure scenarios

Only one of the two demo variables set (the path check stops the set-up before the reset); key or gateway unavailable (live results "Not evaluated"; offline still reported); throttling during the live run (disclosed; paced rerun if budget allows); rules not approved by Monday (recovery condition 2); the spending cap reached before 100 runs (reported with the actual sample).

## Testing

The live script's own unit tests in dry-run mode on the shared builders; the report generated from pytest and the live script, not edited by hand.

## Technical references

[Week 2 evaluation scripts](../../scripts/policy_eval.py) (temporary database and report patterns), [operations.md](../operations.md) (gateway, prices), [config.py](../../app/config.py) (`LOSS_DESK_DB`, `LOSS_DESK_OUTBOX_LEDGER`), [reset_db.py](../../scripts/reset_db.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. Live runs use only the delivery engineer's session credentials; tests never call the network.

## Implementation notes

They describe how the ticket was built. The acceptance criteria are unchanged.

- **Offline:** `SCENARIOS` in `tests/next_request_scenarios.py` holds one row per case of O1 to O24, with the expected outcome and any open question. `tests/test_next_request_scenario_matrix.py` runs each row; a test compares the IDs with the plan.
- **Live sample:** `tests/next_request_sample.py`. Sample A has 100 drafts, sample B 60 drafts and 40 claims that must give none; each has 10 flagged partner claims. The claims, labels and order are pinned by hash before any live run. A pilot of 3 other claims is never counted.
- **Pilot overlap:** the model sees only the line, status, coverage type and evidence types, so the 160 measured drafting calls have 36 distinct inputs, and all 3 pilot inputs are among them. The pilot is a smoke test, not an independent holdout: a prompt or label tuned on it would make the measured claims no longer unseen. The dry run prints these numbers and a test pins them.
- **A draft counts only as delivered:** the page returned to the adjuster must show this run's draft, for the selected request, with the approved text, both review controls and no error, and the stored run must agree. A refusal counts only with its expected message and without a run. The result file holds these checks as yes or no, never the content.
- **Late and cut-off results:** at the end the script waits up to 80 s for results that arrive after their request, then reads every claim again. A claim cut off during its run is listed on its own with its attempts and charge. A result that never came stays unknown.
- **Shown and stored text are both checked for zero tolerance:** a wrong or unsafe text on the returned page is a violation even when the stored text is right.
- **Live runs of 2026-12-24:** a first pilot stopped at its first claim with `access_denied`; a second pilot gave 3 of 3 drafts; then the measured run of 200 claims finished without a stop. All three are kept in the report, and the pilots are in no metric. The three review findings on the report were corrected after these runs; the result files were not changed and no call was repeated.
- **Lines during the live run:** plan section 3 enables the three lines for the temporary database. The script does this by replacing `APPROVED_LINES` in its own process and restores it afterwards. The source stays empty; this is not the activation of NR-11.
- **Latency** is the time from the submission to the resulting claim page, or to open the page for a rule outcome. It is measured inside one process, without a browser or a network to the application.
- **Metric B** counts a claim as correct only if the rule outcome on the page and the result of the submission are both right. The form is submitted on the claims without a draft too, to prove that none is made.
- **Cost:** an attempt without reported use, such as a throttled one, has an unknown cost. The report calls it unknown, never zero, and gives a sum over some attempts as "at least". The usage-based estimate, the conservative limit and the ledger's charge are separate values. The two cost thresholds are "Met" only if the use of every attempt was reported; otherwise they are "Not evaluated", also when the limit is below the threshold.
- **A threshold is "Met" only on the whole sample.** After an early stop it is "Not met" if it cannot be reached any more, else "Not evaluated".
- **Report:** `scripts/next_request_eval_report.py` reads metric names, thresholds and their status from the plan, and replaces only the marked part of `evaluation.md`. It lists every live run, failure and retry. It refuses a pytest result older than the code, a scripted result in the place of a live one, and a live result that does not hold the pinned claims once and in order.
- **Demo step 7** needs a started run while no line is on. The script passes the line to the selection check for that one run on the demo database, as the preview does. Step 9 runs on temporary databases.
- **Limit of the effort comparison:** with no line switched on, the application cannot prepare a draft for the "with the assistant" half. That half was therefore timed as the review of pre-generated drafts, without selecting, preparing or approving in the application. Section 6 of the results states this limit; the work in the application itself has not been timed.
