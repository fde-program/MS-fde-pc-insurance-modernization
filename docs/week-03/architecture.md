# Week 3 architecture: next-request assistant

Decisions are recorded in [ADR 0008](../adr/0008-next-request-assistant.md); diagrams in [workflow](workflow.md); data handling in [security, privacy and retention](security-privacy.md). Module and file names are proposals for the tickets.

## 1. Shape and step types

One assistant, two read-only tools run by the application, one model call, one human decision. The application always runs both tools, in a fixed order, before the model is called. The model is offered no tools, an unexpected tool request in its reply stops the run, and there is no loop. Why: both tools are always needed, neither depends on the other's result, and the request is set by the rules and the adjuster's selection. The trade-offs are in [spec section 2.2](spec.md#22-training-guidance-and-trade-offs).

Every step is one of three kinds, labelled in the UI, the trace and the diagrams:

| Kind | Steps | Can change business state? |
|---|---|---|
| **[D] Deterministic code** | Actor resolution, request and selection checks, request rules, intake flag, run start, tool authorization and execution, cost charging, validation, rendering the note, saving, audit, retention | Writes only run, ledger and audit records |
| **[M] Model** | One call that answers with the item ID and approved phrase IDs | No. Output is IDs, checked before anything is shown |
| **[H] Human** | Select the document for a customer request; approve or reject the draft; choose the recipient; any claim action | Approval records acceptance only; claim actions stay in the existing screens |

## 2. Components and reuse

| Component (proposed) | Responsibility | Ticket | Reuses |
|---|---|---|---|
| Trusted actor boundary | One function that resolves the actor from the server-side session and checks permission and assignment; used by every route, tool execution, the save step, review and audit | NR-03 | `require_actor`, `require_permission`, `ROLE_PERMISSIONS` |
| `app/modernization/next_request_rules.py` | Canonical claim facts, decision table, phrase catalog, which requests are offered, selection check, versioned fingerprint | NR-04 | `build_facts()` and its flags ([claim_brief.py](../../app/modernization/claim_brief.py)), `coverage_view()` |
| `app/modernization/next_request_store.py` | Runs, explanation snapshot, cost ledger, review, retention | NR-05, NR-09 | `transaction()` (BEGIN IMMEDIATE), `record_audit()` |
| `app/modernization/next_request_intake.py` | Partner-intake review flag | NR-06 | `fnol_submissions`, `claims.created_by`; no schema change |
| `app/modernization/next_request_tools.py` | Two read-only projections and one function that authorizes, runs and audits a tool | NR-07 | `TOOL_SPECS` names and permissions ([local_baseline.py](../../app/modernization/local_baseline.py)), unchanged |
| `app/modernization/next_request_prompt.py` | The prompt and the strict check of the answer (V1 to V3) | NR-08 | `ModelRequest`, unchanged |
| `app/modernization/next_request_audit.py` | Check that a run's audit trail is complete; write missing records later; close abandoned runs | NR-08 | `record_audit()`, unchanged |
| `app/modernization/next_request_draft.py` | The run: start, both tools, one model call with one retry, rendering, save | NR-08 | `ModelGateway`, `ModelRequest`, `ModelResult` ([contracts.py](../../app/modernization/contracts.py)), unchanged |
| `app/modernization/next_request_review.py` | One review transaction: all checks, approve or reject, its audit record; refusals recorded | NR-09 | Week 1 scrubber, `record_audit()`, unchanged |
| `app/modernization/next_request_view.py` and `app/templates/_next_request_run.html` | Panel states, stored "why" and trace | NR-09 | Existing table and message styles |
| [app/modernization/bedrock.py](../../app/modernization/bedrock.py) | A Week 3 gateway builder that requires the FDE gateway, a Week 3 response parser that checks for tool requests before reading text, and the set of retryable reasons | NR-02 | `BedrockGateway`, `resolve_route(require_gateway=True)`, timeouts, the existing fallback reasons and their messages ([claim_brief.py](../../app/modernization/claim_brief.py)), cost estimate |
| Routes in [app/routes/web.py](../../app/routes/web.py) and `app/templates/_next_request.html` | Panel, generate, approve, reject | NR-04, NR-08, NR-09 | `verify_csrf`, cooldown pattern, styles, `data-progressive-form` spinner ([app.js](../../app/static/js/app.js)) |
| Access-log path redaction ([policy_logging.py](../../app/modernization/policy_logging.py)) | Template the Week 3 paths so claim numbers never reach access logs | NR-08 | Existing policy-route redaction, extended |
| Week 1 scrubber ([claim_brief_model.py](../../app/modernization/claim_brief_model.py)) | Rejection reasons; the phrase-catalog test | NR-04, NR-09 | Imported, not changed |
| Shared scenario table and scripted fake gateway (`tests/`) | One source for tests, offline evaluation and the demo script | NR-02, NR-10 | pytest fixtures |
| Scripts: `next_request_live_check`, `next_request_eval`, `next_request_demo`, `purge_next_requests` | Live gateway check, live evaluation, demo, cleanup | NR-02, NR-10, NR-05 | Existing script and dry-run conventions; `LOSS_DESK_DB` and `LOSS_DESK_OUTBOX_LEDGER` (both set for the demo) |
| Script: `synthetic_demo`, with `next_request_demo` in `app/modernization/` | Isolated demo with the individually activated request lines; the database mark they need | NR-11 | Pattern of `next_request_preview`; `app_meta` table; recorded submissions of `scripts/pressure.py` |

Not used: Week 2 policy search; `WorkflowCheckpointStore` (no workflow outlives one request); any agent framework or new infrastructure. Drafts and runs are never added to `Repositories.get_claim()` or to `GET /api/claims/{claim_number}`.

## 3. Tools and results

The application calls both tools itself, bound to the run's claim. Every returned value is enumerated; no free text from the claim or its evidence reaches the model.

| Tool | Returns | Never returns |
|---|---|---|
| `get_claim_snapshot` | `claim_status` (status code); `line_of_business` (`homeowners`, `personal_auto` or `unknown`, from the policy number prefix); `intake_details`: `available` or `withheld` | Summary, location, loss-type text, incident date, coverage amounts, names, `JVM-*`, `AS400-*`, policy number |
| `list_claim_evidence` | Up to 20 items `{ref: "E1", category: statement / estimate / photo_note / report / other, status: RECEIVED / VERIFIED / REJECTED}`, newest first; `count` (the full number); `truncated` (true when more than 20). An empty list is a valid result | Titles, bodies, sources, evidence numbers, staff names |

The rules always use the full evidence set; the cap only bounds the prompt. When the partner-intake flag is raised, `line_of_business` is omitted and `intake_details` is `withheld`, because the policy link came from the partner payload. This holds if the flag was raised at run start or when either tool runs: a later clear reading releases nothing, and a flag raised between the tools also applies to the snapshot already read. Coverage is not returned at all.

The existing `TOOL_SPECS` stay as they are and keep describing the two tools on the System page. Their names and `view_claim` permission are used for authorization and audit; the claim number comes from the run, never from a form field or the model.

## 4. Tool execution: server-side authorization

One function runs a tool. Both tools are required, both run with the permissions of the adjuster who started the run (never a service or elevated identity), and both record that run's ID, which the draft also carries (W3-CR23, W3-CR24). For each of the two tools, in this order:

| # | Step | On failure |
|---|---|---|
| 1 | Resolve the actor from the trusted boundary and re-read from the database: the actor still has the tool's permission (`view_claim`) and `draft_next_request`, and is still the assigned adjuster | Security stop `not_authorized`: the tool does not run |
| 2 | Run the read-only projection (SELECT only) for the run's claim | Stop `tool_failed`; a claim or evidence status that is not a listed value counts as a failure |
| 3 | Write the business audit row: run ID, tool, timestamp, authorization result and reason, execution status, latency, actor ID | Stop `audit_failed`; the user is not told the attempt was recorded |

The three steps share one short write transaction per tool (NR-07), so access and the claim cannot change between the check and the record. If access cannot be read, the tool is blocked with `tool_failed` and recorded as `denied`, reason `check_failed`. If the transaction cannot start, nothing ran and nothing can be recorded: `tool_failed`, with a technical-log warning. SQLite's busy timeout is 2 s for each wait, which gives both tools a nominal budget of 8 s for four waits; it is not a strict limit, so the run's deadline is checked again after the tools. A result is released only after its record is committed, and only when both tools succeeded.

Any failure ends the run: the second tool is not run, **the model is not called, and there is no draft and no fallback text**. A blocked tool also writes `next_request.security_stop`, and the user sees "Run stopped for security reasons. Nothing was drafted. The attempt was recorded." Security stops are never retried.

**The model has no tools.** The request sent to it offers none, and no code path runs anything the model asks for. A tool request in the reply is therefore always unexpected and is treated as a security violation, **even when the same reply holds a valid answer**.

**Unexpected tool request in the reply.** The Week 3 response parser checks this first, before it handles any other stop reason, extracts any text or validates anything:

1. If any content block is a tool block (`toolUse` or any other tool type), or the stop reason is `tool_use`, the whole reply is discarded and the parser returns the named reason `unexpected_tool_request`. Accompanying text is not extracted, stored or shown.
2. The run ends as a security stop: no tool runs, no draft, no fallback text, no retry. The user sees the security message above.
3. `next_request.security_stop` is recorded with reason `unexpected_tool_request`, tool name `unregistered` (no tool is offered, so any name is), authorization `denied`, execution status `blocked` and the call's latency. The name and arguments the model wrote are not stored, because they are model output.

The existing parser cannot be reused as it is: `BedrockGateway._parse` ([bedrock.py](../../app/modernization/bedrock.py)) keeps only the text blocks, so a tool request next to valid text would go unnoticed, and it checks some stop reasons first. Week 3 adds the check in front of it for its own calls only; the Claim Brief's parsing is unchanged. The reason travels in the existing `fallback_reason` field, so the shared contract does not change for it. (NR-05 adds one optional field, `reported_units`, for the token counts as reported; the Claim Brief does not set it.)

## 5. Model call: limits, retries and accounting

**Prompt:** fixed, versioned instructions; the selected line's item ID; the phrase catalog (IDs with their text); the two tool results. One user message, one answer, no conversation.

| Limit | Value | Basis |
|---|---|---|
| Run deadline | 45 s wall clock | W3-CR10 (120 s) with margin |
| Attempt start | Only if at least 25 s remain | The existing gateway timeouts: connect 5 s, read 20 s |
| Model calls | 1 per run | One answer is needed |
| Attempts | 2 per run (the call plus at most 1 retry) | Every attempt counts toward cost and the deadline |
| Tool executions | 2, each tool exactly once, before the model call | W3-CR9 |
| Prompt size | At most 6,000 characters; a larger prompt is not sent | Charged as 6,000 input tokens, which is more than it can use |
| Output | 200 tokens per attempt | The answer is a few IDs |
| Cost per run | Two attempts at these caps and the configured prices must cost at most USD 0.01 (W3-WA6); otherwise AI drafting does not start | Checked at start-up and at run start |
| Cost per claim | USD 0.05 (W3-WA6), cumulative in the ledger | Each attempt is charged at its worst case before it starts |
| Active runs per claim | 1 | Prevents double spending and duplicate drafts |
| Cooldown | 15 s per adjuster and claim | Existing Claim Brief pattern |
| Drafts at the same time | 4 per server process, set by `LOSS_DESK_MAX_CONCURRENT_DRAFTS` | A draft holds a request thread for up to 45 s; a cautious first value, to be tuned after a load test |

**Cost charging.** Before each attempt, one short `BEGIN EXCLUSIVE` transaction checks that the claim's ledger total plus the attempt's worst case stays within USD 0.05, and adds that worst case. Amounts are whole millionths of a US dollar, rounded up. A price of zero counts as unset, because it would switch the budget off. Nothing is given back later, so the ledger can only overstate spend. The actual cost reported by the gateway is stored per attempt on the run for reporting; each token count is stored as reported, also when the reply itself is unusable. A count that was not (validly) reported, for example after a timeout, is stored as unknown, not as zero; an attempt with an unknown count has no actual cost, and a run with such an attempt has no total, only the known part. A run that dies mid-attempt has already been charged. An attempt that is stopped before its charge costs nothing. One that is stopped after its charge and before it was sent keeps the charge, and is stored as `not_sent` with zero tokens and zero actual cost.

**Checks before each attempt, also a retry.** The model client is created first. Then access, the full fingerprint, the selection and the 25 s minimum are checked before the charge and again after it, because the charge can wait for a database lock. The second check is made in the thread that calls the gateway, once it runs and directly before the call, because the thread can be scheduled late too. No transaction is open during the call. The clock is read last. A change ends the run `stale` or `not_authorized`. If the second check stops an attempt that is already charged, the charge stays and the attempt is stored as `not_sent` with zero use.

**Enforcing the deadline.** The gateway's timeouts limit single steps, not a whole call. Creating the client and calling the model therefore each run in a short-lived thread, and the request stops waiting 25 s before the deadline for the client and 1 s before it for an answer. The thread makes the second check above and then checks the 25 s once more directly before it starts, and a step that was given up before that never starts. The run then ends with `deadline`; an attempt that was sent is `outcome_unknown`, one that was not is `not_sent`. A result that still arrives is added to the ended run (section 8) without its text; the prompt is let go when the call returns. Nothing is queued, scheduled or repeated.

**Run start.** One `BEGIN IMMEDIATE` transaction inserts the run as `RUNNING` only if the claim has no `RUNNING` run younger than 90 s (twice the deadline). An older `RUNNING` row no longer blocks and is shown as "did not finish"; it can never save (section 8), and the audit recovery closes it as `NO_DRAFT` (`did_not_finish`). The cooldown is checked in the same transaction against the stored runs.

**Retry** (only the existing fallback reasons that are transient):

| Failure (existing fallback reason) | Retry? | Then |
|---|---|---|
| `throttled`, `service_error`, `connection_failure` | Yes, once per run, after 1-2 s with jitter, only if an attempt can still start | No AI draft, existing message |
| `timeout`, `unexpected_error` | No | No AI draft |
| `access_denied`, `missing_credentials`, `not_configured` | No | No AI draft; technical-log warning for the AI platform administrator |
| `malformed_response`, `output_truncated`, `content_filtered` | No | No AI draft |
| Answer fails validation | No | No AI draft; the failed check is shown |
| `unexpected_tool_request` (new, Week 3 only) | **Never**, on either attempt | Security stop: reply discarded, no draft, recorded (section 4) |
| Security stop, `tool_failed` or `audit_failed` during tool execution | **Never** | Run ends before the model call |

There is no repair call. It is reconsidered only if the evaluation shows invalid answers put the W3-CR10 target at risk, as a separate approved change.

## 6. ID-based drafting and validation

The answer is a JSON object with exactly `item_id` (string), `lead_id` (string) and `closing_ids` (list of strings). The model never writes customer-facing text. Every check is deterministic; any failure withholds the whole draft. The model call is only reached when both tools succeeded (W3-CR9), and these checks are only reached when the reply holds no tool request (section 4).

| # | Check | How |
|---|---|---|
| V1 | Shape | JSON object; exactly the three keys; correct types |
| V2 | Matches the selected line | `item_id` equals the item of the line the server recorded at run start (A, B1 or B2); that line is approved |
| V3 | Exact approved wording | `lead_id` and `closing_ids` are exactly the combination that produces the line's approved text; any other combination, even of known IDs, is rejected |
| V4 | Facts unchanged | The fingerprint recomputed at save equals the one at run start |

**Rendering (server):** the approved text of the *selected line*, never text from the model. A is one complete sentence with no closing; B1 and B2 are "Please send us", the document description, and "Thank you." ([exact texts](decision-table.md#7-approval-requested-from-the-claims-manager)). Because the note is assembled only from approved text, amounts, deadlines, decision language, personal details and other documents cannot appear. A test shows that exactly three notes can be rendered and checks them against those exclusions (Week 1 decision-word patterns; e-mail, phone, address and reference patterns; digits; deadline and coverage words; other document names) and the 600-character limit; it runs whenever the catalog changes.

**What the model adds.** Very little: its role is unchanged, but with exact wording only one answer is valid for each line. The value for adjusters comes from the evidence shown, the checks and the ready note. The call is one replaceable step: richer approved wording could give it more to do, and removing it would not change the rest. Either needs approval and evaluation evidence. The adjuster's approval stays mandatory.

The note is displayed escaped. A customer request is labelled "AI-drafted request - not sent - recipient not confirmed"; an internal follow-up "AI-drafted internal follow-up for the evidence reviewer - not sent". The "why" beside it comes from the stored explanation snapshot, not from the model.

## 7. Memory and context

| Memory | Content | Where | Lifetime | Isolation |
|---|---|---|---|---|
| Working memory | The two tool results, the prompt, the answer, attempt count, deadline | Python objects inside one HTTP request | Discarded when the request ends, on success or failure | One run, one claim; never shared |
| Context sent to the model | Instructions, item ID, phrase catalog, two tool results | The one model call (the same prompt on a retry) | Request | No previous runs, no other claims, no rejection reasons, no claim free text |
| Persistent workflow state | Run record (status, explanation snapshot, fingerprint, metrics, phrase IDs and rendered note, review), cost ledger, business audit | SQLite | [Security section 2](security-privacy.md#2-data-inventory-storage-and-retention) | Run read only by the assigned adjuster; audit by the technical lead |

**Context management:** one bounded prompt and no conversation, so there is nothing to summarize or trim.

**No long-term memory.** Nothing from a run is sent to the model again: no earlier drafts, rejection reasons or other claims. Earlier rejections are shown to the adjuster, not the model.

**Expiry:** working memory ends with the request. An open draft cannot be approved after 7 days or once the claim's facts change. Stored text and run rows are deleted on the retention schedule.

## 8. Run lifecycle, explanation snapshot and fingerprint

Run statuses: `RUNNING` -> one of `NO_DRAFT` (with an outcome code, including `security_stop`), `DRAFT`; then `DRAFT` -> `APPROVED`, `REJECTED` or `SUPERSEDED` (a newer draft for the claim). A draft older than 7 days is shown as expired and cannot be reviewed; no status change is needed for that. A `RUNNING` row older than 90 s is shown as "did not finish".

**Explanation snapshot** (stored on the run, shown with the draft so the "why" stays as it was): selected line and table version, item ID, audience, that the adjuster selected it, evidence references with normalized category and status, internal findings with owners, intake flag state and reason, observation time, prompt and model version, fingerprint.

**Fingerprint contract** (versioned, `fp1`): SHA-256 over the claim status, the full evidence set (ID, normalized category, status), coverage availability, the intake flag state and reason, the selected line and table version. The rules, save step and review all use this one function.

**Saving** happens in one short transaction after the model answers: the run must still be `RUNNING` and be the claim's newest run; the actor's permission and assignment are re-checked; the facts are re-read and the fingerprint recomputed; the selection must still be offered and switched on; the audit trail so far must be complete; the run must be within its deadline. The transaction is exclusive from its start, so it does not wait for readers at the commit, and it decides 1 s before the deadline. A late run ends with `deadline`. Storing a failed run's end does not wait past the deadline either: an end that the database does not take in time is stored before the next start of a run, or the recovery closes the run. Any other mismatch ends the run `NO_DRAFT` (`stale` or `not_authorized`) and nothing is saved as a draft. No transaction is held across a model call.

## 9. Failure modes and recovery

| Step | What can fail | Detected by | Action | User sees | Business continues |
|---|---|---|---|---|---|
| Request | No session | Actor boundary | 401 | Choose a role | Yes |
| | Wrong role, not assigned, bad form token | Actor boundary, CSRF | 403, audited, no claim data, no draft | "Not available for your role or this claim" | Yes |
| | Run in progress, cooldown | Run table | Refuse | "A draft is already being prepared" or "Please wait before trying again" | Yes |
| | As many drafts as allowed already run | Slots of the server process | Refuse before the run starts | "AI drafting is busy. Please try again shortly." | Yes |
| | Claim cost budget used | Ledger | No model call | "AI budget for this claim is used. Rule results only" | Yes |
| | AI not configured, prices unset or too high for the caps, gateway missing | Configuration | No model call | "AI drafting unavailable: <reason>" with rule results | Yes |
| Request rules | Records unreadable | Database error | Stop | "Records could not be read. Try again" | Yes |
| | Coverage unreadable, unclassified evidence, unexpected status | Rules | Manual review | "Manual review: ..." with the reason | Yes |
| | Line not approved | Approval gate | No selection control, no model call | "Pending approval" | Yes |
| | Selection missing, unknown, switched off or no longer offered | Selection check at run start | No run, no model call | "Choose one of the listed documents" or "This request is no longer available" | Yes |
| Intake flag | Count missing, invalid, or check fails | Flag check | Flag raised (never cleared by doubt); activation audited even if no run starts | Reason-specific intake banner | Yes |
| | Activation record cannot be written | Exception | Flag and banner stay; technical-log warning; tried again when the claim is next opened | Reason-specific intake banner | Yes |
| Tool execution | Access lost since the run started | Actor boundary before each tool | Security stop; tool not run; model not called | Security message | Yes |
| | Database error | Exception | Stop `tool_failed`; model not called | "No AI draft: the claim records could not be read" | Yes |
| | Empty evidence list | Valid result | Continue | Normal | Yes |
| | Audit write fails or is silently dropped | Exception, read-back | Stop `audit_failed`; model not called; record written later from the run row | "No AI draft: the attempt could not be recorded" | Yes |
| Model call | Throttling, outage, connection | Fallback reason | One retry if allowed, then stop | Existing fallback message | Yes |
| | Timeout, deadline, no time for an attempt | Timers | Stop | "No AI draft: it took too long" | Yes |
| | Budget would be exceeded by the next attempt | Ledger | Stop | "AI budget for this claim is used" | Yes |
| | Audit write for the call fails or is silently dropped | Exception, read-back | Stop `audit_failed`; token use kept; record written later from the run row | "No AI draft: the attempt could not be recorded" | Yes |
| Answer | A tool request in the reply, alone or beside a valid answer | Week 3 response parser, before text is extracted | Security stop: reply discarded, nothing run, no draft, never retried; `next_request.security_stop` recorded | Security message | Yes |
| | Invalid JSON, wrong item, unknown ID, free text | Validator | No AI draft | "No AI draft: <check in plain words>" | Yes |
| Save | Facts changed, access lost, a newer run exists | Save transaction | Stop | "The claim changed while drafting. Try again" or the access message | Yes |
| End | The end's audit record cannot be written | Exception, read-back | Run ends without a draft; record written after the run, before the claim's next run, at start-up or before the cleanup | The run's own message | Yes |
| | The process dies | `RUNNING` row older than 90 s | Closed as `did_not_finish` by the same recovery; nothing is run again. A result that still arrives, or an end that waited in memory with its own reason, time and latency, is added to the closed run, which stays without a draft | "Did not finish" | Yes |
| Review | Stale, expired, already reviewed, access lost, run from another claim | Review transaction | Refuse, audited | Matching message; no change | Yes |
| Retention | Cleanup error | Exception | Technical-log warning; retried at the next start-up or scheduled run | Nothing | Yes |

**Pre-existing limitation:** the claim page itself fails when a claim's frozen coverage snapshot is unreadable ([web.py](../../app/routes/web.py) `_claim_page` calls `coverage_view()` unguarded). The assistant's own functions handle this case (R-COVERAGE-UNREADABLE) and are tested directly; the page failure is not fixed in Week 3. An unknown claim status and an unsupported generation marker that the reader accepts (for example `schemaVersion: 9`) do not break the page: it opens with "Manual review", and an unknown status allows no transition (NR-04).

## 10. User interface

A "Next request" panel on the claim page, between the Claim Brief and Policy wording, rendered only for the claim's assigned adjuster (the server enforces it on every route; hiding is not the control).

- **Evidence on file first (W3-CR26):** "Already on file" lists every evidence record (number, type, title, status, date added) before any choice, and each document choice shows the records of that type, or "None on file". It informs the adjuster and never blocks or selects a choice. Titles are shown to the assigned adjuster only and never reach the model.
- **Two separate areas:** "Internal step - evidence reviewer" and "Customer request - you choose the document", each with its approval status. Nothing is preselected, recommended or called missing.
- **Five states, each with a message variant:**
  1. **Rule result:** no request needed, internal steps only, manual review, or pending approval; "Prepare draft" appears only for an approved line, and a customer request also needs a selected document.
  2. **In progress:** button disabled, "Checking records and drafting...", "This can take up to 45 seconds"; existing spinner.
  3. **No AI draft:** one message naming the reason (AI unavailable, budget used, took too long, failed check, claim changed, or the distinct security-stop message), with the rule result still shown.
  4. **Draft:** the badge for its audience (section 6); Approve and Reject; Reject needs a reason (required, limit shown, "do not include personal details").
  5. **Reviewed:** "Approved. Nothing was sent. Claim status unchanged.", "Rejected. Reason recorded. Nothing was sent.", "Expired" or "Replaced by a newer draft".
- **Partner intake banner** when the flag is raised, with a reason-specific message, in every panel state (including rule results with no draft); Approve then needs the "I reviewed the partner intake" confirmation. Reject does not.
- **Trace (collapsed by default):** run ID; one row per tool execution and model attempt: step, action, authorization (allowed or denied with reason), status, time. Totals: tool executions, attempts, tokens, estimated cost, total time.
- **Duplicate protection:** buttons disabled on submit; the server rejects repeats regardless.
- **Accessibility and layout:** existing styles; result regions announced (`role="status"`); keyboard-operable controls; the trace table collapses to labelled rows on narrow screens, like the claim register.

## 11. Week 1 and Week 2 stay unchanged

- The Claim Brief, its prompt, guard and fallback states; the policy-wording panel with missing-amount checks, citations and its decision notice. Week 3 imports Week 1 checks without changing them and never imports Week 2 policy search.
- The gateway contract and `TOOL_SPECS` are unchanged; Week 3 adds its own builder and response check beside the existing ones; the Claim Brief's parser behaves as before.
- Required regression outcome: existing tests pass unchanged; pinned files are untouched; new tests go in new files.
