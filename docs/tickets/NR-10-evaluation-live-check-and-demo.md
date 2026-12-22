# NR-10 Evaluation, live check and Monday demo

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 4.5-6h, plus a manual live evaluation (about 30-60 min) |
| Depends on | NR-02 to NR-09 (labels and scenario cases can be written earlier) |
| Blocks | Delivery pull request |
| Status | Approved; not started |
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
