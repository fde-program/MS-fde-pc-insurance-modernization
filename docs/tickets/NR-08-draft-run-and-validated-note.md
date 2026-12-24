# NR-08 Draft run: one AI call and a validated note

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3.5-5h |
| Depends on | NR-02, NR-05, NR-07 |
| Blocks | NR-09 |
| Status | Merged to `dev` (PR 33); final independent verification passed. Every request line stays switched off |
| Client approval | Approved 2026-12-22 on the program platform (claims manager). **The revision for decision table 0.4 approved 2026-12-23, 10:47, on the program platform (claims manager)**; changes after the first approval are listed [separately](README.md#week-3-clarifications-after-the-reviewed-version) |

Requirements: W3-CR1, W3-CR2, W3-CR8, W3-CR9, W3-CR10, W3-CR11, W3-CR14, W3-CR23. Design: [architecture sections 5 to 8](../week-03/architecture.md#5-model-call-limits-retries-and-accounting).

## Who it helps and what changes

- **Adjusters:** "Prepare draft" produces one draft, for the document they selected or for the internal follow-up, in the exact approved wording, or a plain reason why there is no draft.
- **AI platform administrator:** every run is bounded in time, attempts and size, each attempt is charged to the claim's budget before it starts, and technical and access logs carry no claim identifiers.
- **Claims manager:** a draft can only contain approved text; the model chooses phrases by ID and never writes customer-facing text.

## Scope

In: `POST /claims/{claim}/next-request` (NR-03 boundary, form token, cooldown, NR-05 run start); running both NR-07 tools in order; the prompt; one model call with at most one retry; limits and per-attempt charging (NR-05); answer validation V1 to V4; rendering through the NR-04 function; the save transaction; technical log lines; access-log path templating for the Week 3 routes.

Out: the draft panel and review (NR-09); tools offered to the model; a loop; repair calls; editing; templates.

## Acceptance criteria

1. The model is called only after both tools returned `ok` in this run. A security stop, `tool_failed` or `audit_failed` during tool execution ends the run with no model call, no charge, no draft and no fallback text.
2. The prompt holds the fixed, versioned instructions, the item ID, the phrase catalog and the two tool results only; no claim free text, identifiers, earlier runs, other claims or rejection reasons.
3. Limits hold as in [architecture section 5](../week-03/architecture.md#5-model-call-limits-retries-and-accounting): 45 s per run; an attempt starts only with at least 25 s left; at most 2 attempts; 6,000 prompt characters; 200 output tokens. Each limit stops with its named reason.
4. Before each attempt, `charge_attempt` (NR-05) must succeed; otherwise the run stops with "AI budget for this claim is used". A retry is charged too.
5. Only `throttled`, `service_error` and `connection_failure` are retried, once per run, after 1-2 s with jitter. Validation failures and unexpected tool requests are never retried, and there is no repair call.
6. The answer passes V1 to V4 in [architecture section 6](../week-03/architecture.md#6-id-based-drafting-and-validation); any failure withholds the whole draft and names the failed check. Free text in place of IDs is rejected and never stored or shown.
7. The note is rendered by the server from the selected line and equals its approved text word for word; the line comes from the run, not from the model.
8. Save is one short transaction: the run is still `RUNNING` and the claim's newest run; actor's permission and assignment re-checked; facts re-read and the fingerprint equal to the start; then any older open draft becomes `SUPERSEDED` and the run becomes `DRAFT` with its phrase IDs and rendered note. Otherwise the run ends `NO_DRAFT` (`stale` or `not_authorized`) and nothing is saved as a draft.
9. Decided, ready-for-decision, manual-review and unapproved cases make no model call (the route refuses them).
10. Every model attempt writes `next_request.model_call`, and every run ends with `next_request.run_finished`. A test follows a saved draft by its run ID to exactly two `ok` tool-call records, one per tool.
11. Technical log lines hold the run ID and a keyed claim pseudonym only; access-log lines for Week 3 paths show a template, not the claim number. Tests capture both.
12. **Unexpected tool request:** when the NR-02 parser returns `unexpected_tool_request`, on either attempt, the run ends as a security stop even if the reply also held a valid answer: no tool runs, V1 to V4 are not reached, no draft or fallback text is saved, and there is no further attempt. `next_request.security_stop` is recorded with the run ID, reason `unexpected_tool_request`, tool name `unregistered`, authorization `denied`, execution status `blocked`, latency and actor ID, and none of the model's text. The adjuster sees the security message. The attempt stays charged.
13. If that security event cannot be written, the run still ends with no draft (`audit_failed`) and the user is not told it was recorded.
14. Existing Claim Brief behaviour is unchanged.
15. The form submits the selected line. Inside the run-start transaction the NR-04 selection check must accept it; a missing, unknown, switched-off or no longer offered value is refused with no run and no charge. The run and `next_request.run_started` record the line. A draft is never approved by the selection.

## Failure scenarios

Tool refused or failed; throttling, service error, connection failure, timeout, access denied, not configured; a forged or outdated selection; invalid JSON; unknown or duplicate IDs; known IDs that do not form the approved text; free text instead of IDs; a tool request alone or beside a valid answer, on the first attempt or the retry; deadline or budget exhausted; facts change during the run; reassignment during the run; a newer run started before the answer arrives.

## Testing

Scenarios from the shared table with the scripted fake gateway for every path above, including attempt counting and charging; an end-to-end test that sends a raw reply holding both a tool request and a valid answer through the real Week 3 parser; validator tests per check; save-transaction tests for stale, reassignment and newer runs; log capture tests. No network.

## Implementation notes

- **Nothing can be drafted in the application yet.** `APPROVED_LINES` is empty, so the route refuses every line. Tests switch lines on for themselves only. Activation is [NR-11](NR-11-enable-scenarios-for-synthetic-demo.md).
- **Boundary with NR-09:** NR-08 adds the route, not a button. The answer is a redirect to the claim page with one fixed message, so a page refresh never starts a second run. A saved draft is not visible until NR-09.
- **Modules:** `next_request_prompt.py` builds the prompt and checks the answer (V1 to V3); `next_request_draft.py` runs the steps and calls the model; `next_request_audit.py` checks that a run's audit trail is complete and writes missing records later; `render_note()` (NR-04) writes the text; `save_draft()` in the run store saves it.
- **Start:** `begin_run()` reads access, facts and the intake flag itself, in the run-start transaction, and is the only application code that calls `start_run()`. The store refuses an unknown flag state, and a reason beside a flag that is not raised.
- **Before every attempt, twice:** access, all facts in the fingerprint (with the flag's state and reason), the selection and the 25 s minimum are checked before the charge and again after it. The second check is made by the thread that calls the gateway, once it runs and directly before the call, because both the charge and the start of the thread can be delayed. It closes its database connection before the call, so no transaction is open while the provider works. It is the same check as at save, so no attempt starts for a draft that could no longer be saved. The clock is always read last, because the reads can wait for a lock too. The model client is created before these checks and before the charge; if that fails, nothing is charged.
- **Charged but not sent:** if the check after the charge stops the attempt, the charge stays. The attempt is stored as `not_sent` with no tokens and no cost, and has no `next_request.model_call` record, because no call was made. `run_finished` counts it in `model_attempts`.
- **Verified writes:** SQLite can drop or change a write without an error. Every audit record is therefore read back, and every change of a running row must change exactly one row and is read back too. Otherwise the transaction is rolled back.
- **No draft without its audit trail (criterion 10):** the save transaction also requires the run's start record, exactly the two `ok` tool records and one record for each call that was sent.
- **When a record cannot be written,** the run ends `NO_DRAFT` with its real token use, and the claim is free again. The missing records are written from the run's row as soon as the audit log takes them: directly after the run, before the claim's next run, at every start of the application, and before the daily cleanup. They carry `recovered: true`. If the record of a tool step fails, the run's row keeps that record's content (tool, authorization, execution status, latency), and only that step is recorded later, with its security stop if access was denied. A step that was never reached gets no record, however often the recovery runs. No tool or model call is repeated.
- **When a process dies,** the same recovery closes the run after 90 s as `did_not_finish`, or as `security_stop` if one is on record. An attempt without a result becomes `outcome_unknown`. If its result still arrives, the closed run gets the real status and token use, and a tool request makes it `security_stop`. Newer `model_call` and `run_finished` records with `late: true` replace the earlier ones; the newest record counts. The run stays `NO_DRAFT` and never becomes a draft.
- **A run is worked on once.** `prepare_draft()` takes the run in one step, so a stopped run cannot go on even if its end could not be stored.
- **Deadline of the whole run:** the save waits for readers and writers before its checks, not at its commit, and decides 1 s before the deadline. It either commits in time or saves nothing. Every other wait for the database, also the one that stores a failed run's end, stops at the deadline or 0.25 s before it, so that the request is answered in time, and a retry that could not start in time is not waited for. The gateway's timeouts limit single steps only, so creating the client and calling the model each run in a thread of their own. The request waits for the client until no attempt could start any more (25 s before the deadline) and for an answer until it could not be saved any more (1 s before it). Then the run ends with `deadline`. The thread makes the second check itself and then looks at the clock once more, directly before the gateway is entered, because it can be scheduled late. A step that has not started by then, or that the request has given up, never starts: a charged attempt is then `not_sent`.
- **An answer after that** never becomes a draft. An attempt that was sent is stored and recorded as `outcome_unknown`. When the call returns, its thread lets go of the prompt and of the answer's text at once and keeps only codes and numbers. It waits until the request is over, adds the real status and token use to the ended run, as described above, and ends; a tool request makes the run `security_stop`. It starts nothing and is not a background worker. Until the provider call returns it holds the prompt, because a request that was sent cannot be taken back.
- **One at a time:** the request, a late answer and a kept end of the same run never store its end at the same moment. A late answer or a kept end is stored with the time and latency of the request, whoever stores it. One case is different: if the recovery closes a run after 90 s while its request is still working, the run keeps `did_not_finish` (or `security_stop`) without a latency. A request stops at 45 s, so this needs, for example, a suspended computer. The run has no draft, and the real use of its attempt is still stored.
- **An end that the database does not take in time** is kept in memory and stored before the next start of a run in that process: codes, token counts, cost and times only, never the answer's text. It keeps the time and latency of the run itself; `run_finished` then names that time in `occurred_at`. This also holds if the recovery, for example in another process, has closed the run meanwhile: the run gets its own failure code, time and latency instead of `did_not_finish`, and one newer `run_finished` record with `late: true`. A security stop on record stays one. If the process ends first, the recovery closes the run after 90 s and an attempt whose result was not stored stays `outcome_unknown`; its codes and token counts are then only in the technical log.
- **Cleanup:** expired texts are always cleared. An expired run row is kept only while that run still needs the recovery; if the affected runs cannot be determined, all rows are kept and the command ends with exit code 1.
- **Save:** besides the fingerprint, the selection check runs again. The fingerprint does not hold evidence titles, which decide whether line A is offered. The store itself also refuses a late or superseded run and any text other than the line's approved text.
- **Failure codes:** `security_stop`, `tool_failed`, `audit_failed`, the gateway's reasons, `prompt_too_large`, `deadline`, `claim_budget_used`, `answer_shape` (V1), `answer_item` (V2), `answer_wording` (V3), `stale` (V4, or a newer run), `not_authorized`, `run_not_active`, `did_not_finish`, `database_error` and `unexpected_error`.
- **Cooldown:** 15 s per adjuster and claim, separate from the other two. Only a run that starts uses it. It is checked against the stored runs in the run-start transaction, so it also holds for simultaneous requests and several server processes.
- **Form:** the guard runs before the form is read. A missing, repeated or non-text token is refused and recorded like a wrong one; such a line is an unknown selection. If access cannot be read, the answer is 503 and nothing starts.
- **Access logs:** every claim page and claim API path is logged as a template without its query, also the claim search. This changes the log line only. Other routes are logged as before, so policy numbers, evidence numbers and the name in the role picker's message can still appear there.
- **Not measured:** the prompt `next-request-v1` has never been sent to the live model. The passed live check used other instructions. NR-10 measures it.

## Backlog (deferred, not built)

| Item | Effect today | Proposed change |
|---|---|---|
| Test of the thread's clock | One helper test reads a private attribute of `threading.Condition` and waits for it in a loop without a time limit | Use a public signal and a time limit |
| Memory test: text kept as a plain string | The memory tests look for prompt and result objects, so a prompt or an answer kept only as a string is not noticed. A separate memory scan of the current code found none | Also search the process for the test's own marker text |
| Memory test: answer of a late retry | No test looks for an answer's text that is kept only after a late second attempt. The same scan found none | Repeat the late-answer memory test for the retry |
| Memory test: error raised by the gateway itself | No test checks that such an error, whose frames hold the prompt, is let go. The same scan found none | Check the memory after the gateway raises, in time and late |

## Integration notes from the NR-05 review

The NR-05 run store does not enforce these; they detail criteria 3, 8 and 15, which are unchanged.

- **Start:** read the claim facts, check access and call `check_selection()` inside the run-start transaction, and test that whole sequence.
- **Deadline:** check the 45 s deadline and the 25 s minimum again after waiting for a database lock. The store itself still accepts a charge or a finish for a run past its deadline.
- **Late answers:** a run that is past its deadline or no longer the claim's newest ends without a draft, although its token usage may still be recorded. The check belongs in the save transaction, together with access, assignment and fingerprint; consider a guard in the store as well.
- **Output cap:** pass the run's 200-token cap to `ModelRequest`, whose default is 300; otherwise an attempt can cost more than it was charged.
- **Prompt bound:** compare the 6,000-character limit, instructions included, with real token use in the live evaluation.
- **Codes only:** pass fixed codes, never free text, as intake state, intake reason (NR-06) and failure code; they enter the permanent audit log.

## Integration notes from the NR-06 review

NR-06 does not enforce these; the acceptance criteria are unchanged.

- **Intake values are easy to leave out:** `start_run()` treats a call without them as "no flag", so a flagged claim would get an empty snapshot state and no run-level flag record. It also accepts any reason text beside a state that is not `raised`. Before the route uses it, make it require an `IntakeFlag`, or read the flag inside the run-start transaction, and test a flagged claim through the route.
- **Access guard:** `require_claim_access()` (NR-03) reads role and assignment in two queries without a transaction. No route uses it yet. Before the first one does, make it read both in one transaction, as the claim page does since NR-06.
- **At save,** read the flag again and recompute the fingerprint with it.
- **Access logs:** the existing filter still lets ordinary claim-page URLs through with the raw claim number. This is older than Week 3; include those paths in the redaction work and its tests (criterion 11).

## Integration notes from NR-07

The acceptance criteria are unchanged.

- **Call `run_tools()` once per run, outside every transaction,** and read `results` only when `failure` is empty.
- **After a failure,** end the run with `finish_run()`, passing `failure` as the failure code and `executions` as the tool count. NR-07 does not close the run row, and an open one blocks the claim for 90 s.
- **`RunRefused`** means the run is no longer active or does not match its stored row: make no model call and save no draft.
- **Messages:** only `security_stop` may say that the attempt was recorded.
- **Deadline:** the tools' nominal budget for database lock waits is 8 s, and real waits can take longer. Check the deadline and the 25 s minimum against the clock directly before each model attempt, after the tools and after `charge_attempt()`, which can wait too.
- **Intake flag at run start:** `start_run()` must receive the real flag. The tools treat an empty stored state as "withhold".
- **Intake flag after the tools:** the tools read the flag for the last time in the second tool's transaction. The check at save cannot take back what a model request already held. Before each attempt, including a retry, read the flag again and compare its state and its reason with the run's stored ones; if either differs, end the run as `stale` without that attempt. Its draft could not be saved anyway, because the fingerprint holds the flag.

## Technical references

[bedrock.py](../../app/modernization/bedrock.py), [policy_logging.py](../../app/modernization/policy_logging.py) (access-log redaction), [app/routes/web.py](../../app/routes/web.py) (cooldown pattern).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. Tests never call the network.
