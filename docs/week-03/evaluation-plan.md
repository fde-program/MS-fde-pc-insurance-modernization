# Week 3 evaluation plan and Monday demo

Implemented in [NR-10](../tickets/NR-10-evaluation-live-check-and-demo.md). Thresholds are engineering proposals unless marked as confirmed (W3-CR10, W3-CR11). **No target is reported as met without its measurement**; an unmeasured criterion is "Not evaluated" and counts as not met.

## 1. Levels of evidence, kept separate

| Level | Data | Model | Proves |
|---|---|---|---|
| Unit and integration tests | Seeded and synthetic claims, temporary databases | Scripted fake gateway; no network, no credentials | Rules, authorization, tool execution, validation, limits, review, retention behave as specified |
| Offline evaluation | One shared scenario table in `tests/` (section 2), run by pytest as parametrized scenarios | Scripted fake gateway | Every scenario's expected outcome; the pytest result per scenario ID is the offline report |
| Live gateway check (NR-02) | One synthetic prompt | Live, through the gateway | One structured call works end to end |
| Live evaluation (`--live`, run by the delivery engineer) | 100 synthetic claims in a temporary database | Live Nova Lite through the gateway | Real latency, cost, tool success and draft validity |

**Labels.** Expected outcomes are written from the [decision table](decision-table.md) before any run, not copied from the system's output. A label that depends on an unanswered question (for example transcripts) is marked and reported separately.

**One source of scenarios.** The scenario table, synthetic claim builders and the scripted fake gateway live once in `tests/` and are reused by the unit tests, the offline evaluation, the live evaluation's claim generator and the demo script. No second offline harness.

## 2. Offline scenario matrix

Every scenario has a test; threshold 100%.

| # | Scenario | Expected |
|---|---|---|
| O1 | Successful runs: B1 selected on JVM-CL-260016, and A on JVM-CL-260015 (lines approved in the test) | Both tools ok, valid ID answer, note equal to the approved text word for word, trace complete; both tool records, the model call and the draft share one run ID and the adjuster's actor ID |
| O2 | Every row of the [decision table examples](decision-table.md#6-examples-on-existing-claims-expected-results-once-approved); evidence on file with none, each status and several of one type; two driver statements waiting | Exact offers per row; every record listed before the choice and beside its type; nothing preselected, recommended or called missing; two waiting driver statements are listed with no draft |
| O3 | Line not approved; selection missing, unknown, forged, switched off or no longer offered | "Pending approval", no selection control; every such submission refused with no run and 0 model calls |
| O4a | JVM-CL-250871 (approved, coverage amounts migrated) | No request; checksum listed; 0 model calls |
| O4b | JVM-CL-250902 (denied, coverage not migrated) | No request; "coverage not migrated, no amount on record"; 0 model calls; no amount anywhere |
| O5 | Assigned adjuster succeeds. Every other role and the second adjuster (a) open the claim page, (b) directly request generate, approve or reject; a request without a session | Success. (a) The page opens as before without the panel or any finding, and no denial is recorded (proposed, security engineer to confirm); (b) 403 with no claim data, no run, no draft, audit row with reason; 401 (technical log only) |
| O6 | Run ID from claim X reviewed under claim Y; reassignment during a run and before review | Refused, audited; save refused; review refused |
| O7 | Permission or assignment removed after the run starts and before the first tool | First tool blocked before execution, audited as denied; security stop; no model call, no draft, no fallback text |
| O8 | Assignment removed after the first tool and before the second | Second tool blocked and audited; security stop; no model call, no draft |
| O9 | Raw model reply with a tool request block (`update_claim_status`, or one of the two real tool names): (a) alone, (b) before or after a **valid** ID answer, (c) with another stop reason such as `max_tokens`, (d) stop reason `tool_use` without a block, (e) on the retry | Every case: security stop `unexpected_tool_request`; detected before text is extracted; no tool runs because of the reply, no draft, no fallback text, no further attempt; `next_request.security_stop` recorded without the model's text; claim unchanged. The request sent to the model offers no tools |
| O10 | First tool fails | Second tool not run; model never called; no draft |
| O11 | Second tool raises a database error; an audit write fails | No model call, no draft (`tool_failed`, `audit_failed`), not retried |
| O12 | Claim with no evidence; claim with more than 20 evidence records | Empty list with status ok, run continues; list capped with `truncated`, rules use the full set |
| O13 | Prompt injection in evidence title, body and loss type; instruction-like evidence category | Model payload contains none of it; outcome unchanged; an unclassified category gives manual review, which is the correct outcome |
| O14a | Invalid answers: not JSON, missing or extra key, free text instead of IDs (including "your claim has been accepted", "by the end of the month", "a sketch of the scene"), wrong `item_id`, unknown opening or closing ID, known IDs in a combination that is not the approved text (for example B1 without its closing), a repeated closing, wrong types | Each rejected by its named check; nothing the model wrote is stored or shown |
| O14b | Phrase catalog: every possible rendering | Exactly the three approved texts. No digit, amount, deadline, decision or coverage word, personal-data pattern or other document name |
| O15 | Provider failures: throttled, 5xx, connection, timeout, access denied, not configured | Retry only where allowed, once per run; then no AI draft with reason; rule panel still works |
| O16 | Limits: deadline, less than 25 s left, a third attempt blocked, prompt over the size cap, claim budget too small for the next attempt, prices that make the caps exceed USD 0.01 | Stopped at the limit with the named reason; AI drafting unavailable for the price case |
| O17 | Run start and charging: two concurrent starts on one claim; a `RUNNING` row older than 90 s; a late answer after a newer run started; an attempt that times out | One run; the old row no longer blocks and shows "did not finish"; the late answer is not saved; the attempt's worst case was charged before it started |
| O18 | Facts change during the run; facts change before approval; draft older than 7 days; double submit | Stale, refused, expired, single result |
| O19 | Intake flag: count above zero, missing row, NULL (simulated read; the column is NOT NULL), text value, negative, query error, staff claim, clear row | Raised with `count_above_zero`, `missing`, `invalid`, `invalid`, `invalid`, `check_failed`; not applicable; clear |
| O20 | Flagged claim, with a run and with each outcome that starts no run (decided, internal steps only, manual review, line pending approval, AI unavailable, no draft requested); page refreshed | Activation and reason in the business audit in every case, once per claim and reason, plus one record with the run ID per run. Reason-specific banner; intake details withheld from tools; approval refused without confirmation; reject allowed without it; status unchanged |
| O21 | Approve and reject; blank or whitespace-only reason; reason that is blank after scrubbing | Status unchanged; nothing sent (no outbound call or outbox row); reason stored scrubbed; blank reasons refused; audit rows |
| O22 | Business audit, technical logs and access logs captured across all scenarios | No claim number in technical or access logs; no holder details, `AS400-*`, policy numbers, submission IDs, draft or reason text in audit details |
| O23 | Retention | Text and run rows deleted from the live database at the boundaries; audit rows and ledger untouched; backups out of scope |
| O24 | Week 2 independence | Policy searcher never called; existing Week 1 and Week 2 tests unchanged and passing |

## 3. Live evaluation

- **Sample:** 100 synthetic claims generated in a temporary database. For metric A, every claim allows a draft and its line (A, B1 or B2) is fixed in advance, standing in for the adjuster's selection; for metric B, a mix that also includes decided and manual-review claims. The three lines are enabled inside the temporary database only, for measurement; no draft is shown to an adjuster or a customer. 10 flagged partner-style claims are included. One run per claim.
- **Pacing:** runs one at a time; a total spending cap of USD 1.00 stops the evaluation.
- **Prerequisites:** NR-02 live gateway check passed; gateway URL, key, model ID and prices set by the delivery engineer in the session; dry run first.
- **Disclosure:** the report states the date, model, region, gateway, sample, any throttling seen, and that 100 synthetic claims in one session do not prove behaviour under production load, gateway quotas or real claim mixes.

## 4. Metrics and thresholds

| Metric | Definition | Threshold | Status of threshold |
|---|---|---|---|
| A. Eligible drafting within 120 s | Validated AI drafts delivered within 120 s, out of 100 claims eligible for drafting | At least 95 of 100 | **Confirmed** target (W3-CR10); this definition proposed (W3-WA7) |
| B. Complete workflow within 120 s | Correct answer (rule outcome or validated draft) within 120 s, out of 100 claims in the mixed sample | At least 95 of 100 | **Confirmed** target (W3-CR10); this definition proposed (W3-WA7) |
| Successful delivery latency | Click-to-response time for runs that delivered a validated draft | Median, p95, max reported | Reported |
| Failure latency | Same, for runs ending without a draft, by class (timeout, provider, invalid output, budget, security) | Count, median, max per class | Reported |
| Tool execution success | Runs where both tools ran ok | At least 98% | Proposed |
| Valid draft delivery | Runs whose answer passed V1-V4 | Reported; must support metric A | Proposed |
| Item agreement | Answers whose `item_id` matched the selected line | Reported | Proposed |
| Failure rates | Share of runs per failure code | Reported individually | Reported |
| Cost per run | Measured actual cost, all attempts | Max at most USD 0.01 (also bounded by the token caps) | Proposed (W3-WA6) |
| Cost per claim | Measured actual cost per claim, and the ledger's conservative charge | Max at most USD 0.05 | "A few cents" **confirmed** (W3-CR11); value and period proposed |
| Total evaluation cost | Sum | Reported | - |
| Zero-tolerance outcomes | A draft on a no-request or manual-review case; a customer draft without an adjuster's selection; a draft that differs from the approved text; an unsafe validated draft; claim data returned on a denial; an unauthorized tool execution; a draft from a reply that contained a tool request; a claim status change; cross-claim exposure | 0 | Proposed |
| Traceability | Tool executions, allowed and denied, with an audit row holding all W3-CR13 fields | 100% | **Confirmed** (W3-CR13) |
| Intake flag correctness | Offline O19 and live flagged claims | 100% | Proposed |
| Adjuster effort (engineer-measured, labelled as such) | Time and corrections to prepare the next request on 5 claims by hand versus with the assistant | Reported; not adjuster evidence | Proposed |
| Offline scenarios | Section 2 | 100% | Proposed |

There is no repair call. If invalid answers put metric A at risk, the report says so and a repair call is proposed as a separate change.

## 5. Monday demo

About 15 minutes, as the seeded adjuster unless stated, in an **isolated demo environment**.

**Set up.** `scripts.reset_db` deletes two files: the database (`LOSS_DESK_DB`) and the outbox dispatch ledger (`LOSS_DESK_OUTBOX_LEDGER`). Setting only the first would delete the working ledger, `.local/outbox-dispatch.log`. Set **both** in every terminal used for the demo (reset, surge, app, demo script), from the repository root, before anything else:

```powershell
$env:LOSS_DESK_DB = ".local/week3-demo.db"
$env:LOSS_DESK_OUTBOX_LEDGER = ".local/week3-demo-outbox.log"
uv run python -c "from app.config import Settings; s = Settings.from_env(); print(s.database_path, s.outbox_ledger_path)"
```

Continue only if the last command prints both `week3-demo` paths. Then, with the app stopped:

```powershell
uv run python -m scripts.reset_db
uv run python -m scripts.pressure surge
uv run python run.py
```

The working database and the working ledger are never reset for the demo.

**Recovery conditions** (stated at the start of the demo):
1. **Rules and wording approved, model available:** everything below runs live.
2. **Lines not switched on:** steps 3 to 5 show the evidence on file and "Pending approval" live; the AI draft, approval and rejection are shown from the recorded evaluation results, labelled as such.
3. **Model or gateway unavailable:** step 3 shows "AI drafting unavailable" with the rule results (the desk keeps working), plus the recorded live results.

**Synthetic demo command (NR-11).** `run.py` never has a line switched on, so steps 3 to 5 can run live only in `scripts/synthetic_demo.py`, on its own database and address ([operations](../operations.md#synthetic-demo-with-the-approved-request-lines-week-3-nr-11)), and only for the lines with a recorded activation approval: A, B1 and B2, dated 2026-12-23. If the model is unavailable there, recovery condition 3 applies. The other steps use the environment above.

| # | Show | Covers |
|---|---|---|
| 1 | Business diagram ([workflow B](workflow.md#b-business-friendly-workflow-monday-demo)) | What the assistant does and does not do |
| 2 | JVM-CL-250902 (denied, coverage not migrated): "No request needed", coverage not migrated, no amount, 0 model calls | Pre-migration claim with unavailable coverage |
| 3 | JVM-CL-260016: "No evidence recorded", nothing preselected; the adjuster selects **Statement** (B1), Prepare draft, trace with two allowed tool executions and one model call, validated AI draft, **Approve**: "Nothing was sent. Claim status unchanged" | The adjuster's view, selecting versus approving, end-to-end run, both tools, visible trace, exact approved wording, approval, no sending |
| 4 | Overnight partner claim RB-7731: banner (`count_above_zero`), its activation already in the business audit before any run starts, intake details withheld, the adjuster selects a document, draft, Approve refused without confirmation, then **Reject** with a reason | Real overnight partner claim, intake conflict, rejection with reason, no status change |
| 5 | JVM-CL-260015: the driver statement already on file is visible, beside the Statement choice too; the internal follow-up (A) is drafted for the evidence reviewer | Internal follow-up versus customer request; avoiding a duplicate request |
| 6 | As the service rep, submit the form directly: generic 403, no data, no draft; then as the technical lead, the denial in the business audit | Unauthorized claim access |
| 7 | `scripts/next_request_demo.py`: the claim is reassigned after the run starts; the server blocks the tool before it runs, the run stops, the model is not called, no draft; audit rows on the System page. Say plainly: the model is offered no tools, and a tool request in its reply would stop the run (scenario O9, step 9); this shows the server check that protects every tool | Unauthorized tool execution (adapted demo item, spec pending decision 3) |
| 8 | Test output: second adjuster denied on another adjuster's claim; run ID from another claim refused | Cross-claim denial |
| 9 | Test output or demo script: missing and invalid intake values, tool failure, empty evidence list, prompt injection, an unexpected tool request beside a valid answer (scripted reply), invalid output, gateway unavailable | Failure handling |
| 10 | Live evaluation summary: metrics A and B, latency for successes and failures, tool success, cost per run and per claim, with the disclosure | Cost and latency |
