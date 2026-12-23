# NR-08 Draft run: one AI call and a validated note

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3.5-5h |
| Depends on | NR-02, NR-05, NR-07 |
| Blocks | NR-09 |
| Status | Revised for decision table version 0.4 (criteria 6, 7, 9 and 15); not started |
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
