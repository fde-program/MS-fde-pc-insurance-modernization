# Week 3 security, privacy, audit and retention

Every access rule and retention period here is a **working assumption proposed by engineering** (W3-WA4, W3-WA5), not an approved requirement. The security engineer has agreed with least privilege and data minimization, and has confirmed that application-run tools meet her expectations provided both use the adjuster's permissions (W3-CR24). The periods, the assigned-adjuster rule and role visibility are not confirmed.

## 1. Access control

Enforced on the server for every route, through one trusted actor boundary (NR-03). Hidden controls are not the security boundary.

| Action or data | Assigned adjuster | Another adjuster | Service rep, evidence reviewer | Technical lead |
|---|---|---|---|---|
| Rule results and evidence on file in the "why" panel | Yes | No | No | No |
| Select a document, prepare a draft, approve, reject | Yes | No (403) | No (403) | No (403) |
| Stored draft text | Yes, on the claim page | No | No | No |
| Rejection reason | Yes, on the claim page | No | No | No |
| Run trace (steps, authorization, status, latency, attempts, tokens, cost) | Yes, on the claim page | No | No | Through the business audit on the System page |
| Business audit records (section 4) | No | No | No | Yes, System page (`view_system`) |
| Technical logs | Operators of the host | | | |

- New permission `draft_next_request`, held by the adjuster role only ([app/domain.py](../../app/domain.py)).
- **Claim-level rule (W3-WA4):** the actor must be the claim's `assigned_actor_id`. Every role can view every claim today and every seeded claim is assigned to the one seeded adjuster; this rule is new. A second synthetic adjuster exists only in test fixtures and in the isolated demo preview, to prove and show the cross-claim rule; the normal application does not have them.
- **Every protected read and write is checked:** panel rendering, run start, each tool execution, saving the draft, approve and reject. A reassignment during a run prevents saving; after reassignment the previous adjuster loses access to the run, and the new adjuster sees it (W3-WA4, to confirm).
- **Both tools use the adjuster's permissions (W3-CR24).** Each tool runs as the adjuster who started the run, with that adjuster's permissions and claim assignment re-read just before it runs. There is no service account, system actor or elevated access; if the adjuster could not do it, the tool does not run. The adjuster's identity itself is simulated in the prototype (section 5).
- A run can be reviewed only through its own claim's URL; a run ID from another claim is refused.
- Denials return a generic message and **no claim data**, create no run, call no model, generate no draft, and are recorded (section 4).
- Drafts, reasons and traces are never added to `Repositories.get_claim()` or to `GET /api/claims/{claim_number}`, which every role can read today.
- Whether the claims operations director needs her own view of runs is pending; until then she sees them through an authorized demonstration.

## 2. Data inventory, storage and retention

All periods are working assumptions (W3-WA5).

| Data | Stored where | Minimization | Readers | Retention (proposed) |
|---|---|---|---|---|
| Working memory (prompt, answer, counters) | Process memory, one request | Enumerated tool results only; no claim free text | Nobody | End of request |
| Tool results | Process memory | [Architecture section 3](architecture.md#3-tools-and-results) | Nobody | End of request |
| Raw model output | Not stored | Failed check code kept instead | - | - |
| Draft note and its phrase IDs | `next_request_runs.note_text` (new table, application SQLite database) | Rendered by the server from the approved phrase catalog; no model-written text | Assigned adjuster | Text deleted 90 days after the run. An open draft cannot be approved after 7 days |
| Rejection reason | `next_request_runs.rejection_reason` | Required; at most 500 characters; scrubbed with the Week 1 scrubber, and must still be non-blank after normalization and scrubbing; UI asks for no personal details | Assigned adjuster | Deleted 90 days after the run |
| Run metadata and explanation snapshot (status, rule and version, evidence references, findings, flag, fingerprint, outcome and failure codes, attempts, tokens, cost, latency, reviewer, timestamps) | `next_request_runs` | No free text | Assigned adjuster (trace and "why") | Row deleted 1 year after the run |
| Claim cost ledger (claim ID, charged USD at worst case per attempt, attempt count, updated time) | `next_request_cost_ledger` (new table, one row per claim) | No content | Code only | Kept while the claim exists, so the per-claim budget stays cumulative after run rows are deleted. It holds totals only, so keeping it does not keep any run detail |
| Business audit records | Existing `audit_log`, through `record_audit()` | Metadata only (section 4) | Technical lead | **Append-only, never deleted by Week 3** (section 3) |
| Access logs | stdout (uvicorn) | Every claim page and claim API path templated and its query dropped, no claim numbers (NR-08) | Host operators | Host log retention |
| Technical logs | stdout (logger `loss_desk.next_request`) | Run ID and a keyed pseudonym of the claim (the Week 2 pseudonymizer); never the claim number, actor, names or text | Host operators | Host log retention; the app keeps no log files |

The two new tables are added to `TABLES_IN_DELETE_ORDER` so `reset_db` clears them.

## 3. Retention cleanup

Hiding expired data on screen is not cleanup. Cleanup deletes it:

- **What:** sets `note_text` and `rejection_reason` to NULL after 90 days; deletes run rows after 1 year. Nothing else is touched.
- **Audit rows are not deleted.** The audit log is append-only ([architecture](../architecture.md)). Week 3 audit rows hold metadata only and follow the existing audit policy. Deleting them would need the security engineer's decision and an explicit ADR exception (pending decision 4).
- **How:** one function in a short transaction. `PRAGMA secure_delete = ON` is set on every application connection, not only for the cleanup: an ordinary update moves a row inside the file, and without the setting its old text would stay readable there. Deleted content is therefore overwritten in the database file, not just unlinked. The phrase IDs are cleared together with the draft text.
- **When (no scheduler or background worker, ADR 0001):** at application start-up, and by `uv run python -m scripts.purge_next_requests` (`--dry-run` shows counts), intended to be run daily by an operating-system scheduler. Both use the same function.
- **Missing audit records first:** both write audit records that a run could not store (section 4) before they delete anything. Texts are cleared in any case. A run whose records still cannot be written keeps its row until they are; other expired rows are deleted as usual. If the affected runs cannot be determined, all rows are kept. In both cases the command exits with an error.
- **Lateness:** up to the interval between scheduled runs, or until the next start if no schedule is set. This is stated, not hidden.
- **Proof:** tests read the raw tables after cleanup and show the values and rows are gone and that other data, including audit rows and the ledger, is untouched.
- **Scope of the claim:** this is verified deletion in the live database. Copies, backups, host logs and the temporary rollback journal that SQLite deletes after each write are outside it and are documented for the security engineer.
- **Journal mode:** the guarantee assumes SQLite's default rollback journal (`journal_mode = delete`), which the application uses. In write-ahead logging (WAL) mode, which the application never turns on, deleted text can stay in the main file until a checkpoint, for example when the last connection closes. A database switched to WAL by another tool is outside this guarantee.
- The read-side filter that hides expired drafts stays only as a second line of defence.

## 4. Business audit records and technical logs

Two separate stores with different readers. This reconciles the client technical lead's requirement (claim number in the business audit) with the AI platform administrator's (no raw claim identifiers in technical logs):

| | Business audit | Technical and access logs |
|---|---|---|
| Purpose | Who did what to which claim, for the business | Operating the service |
| Store | `audit_log` table, application database | stdout |
| Readers | Technical lead only, on the System page (`view_system`); adjusters see their own run's trace on the claim page, not the audit log | Host operators only; not shown in the application |
| Claim identifier | Claim number (same pattern as existing `claim.create` rows) | Keyed pseudonym only (W3-CR14); access-log paths templated |
| Contains | The events below: who, when, which claim, run ID, authorization, status, latency and cost | Event, run ID, claim pseudonym, outcome or failure code |
| Never contains | Policyholder name or address, loss location, `AS400-*` references, policy numbers, partner submission IDs, draft text, rejection text, model output, prompts | All of those, plus claim numbers and actor IDs |

**Business audit events** (actor ID and timestamp are the record's own columns):

| Action | Recorded fields (details) |
|---|---|
| `next_request.denied` | claim number (if the claim exists), reason (`no_permission`, `not_assigned`, `invalid_form_token`, `run_from_other_claim`) |
| `next_request.run_started` | run ID, claim number, table version, selected line (`A`, `B1` or `B2`). For B1 and B2 the record's actor is the adjuster who selected the document |
| `next_request.intake_flag` (activation, no run needed) | claim number, flag `raised`, reason (`count_above_zero`, `missing`, `invalid`, `check_failed`), resulting actions (a list) `human_review_shown`; no run ID |
| `next_request.intake_flag` (at run start) | the same fields plus run ID; resulting actions `intake_details_withheld`, `approval_requires_confirmation` |
| `next_request.model_call` | run ID, claim number, step, attempt, status, latency ms, input and output tokens, estimated cost. An attempt that was charged but never sent has no such record; the run stores it as `not_sent` |
| `next_request.tool_call` | run ID, claim number, step, tool name, authorization (`allowed` or `denied`) and reason (empty when allowed; otherwise `no_permission`, `not_assigned`, or `check_failed` when access could not be read), execution status (`ok`, `error`, `blocked`), latency ms |
| `next_request.security_stop` | run ID, claim number, reason (`not_authorized`, `unexpected_tool_request`). For `unexpected_tool_request` also: tool name `unregistered`, authorization `denied`, execution status `blocked`, latency ms; never the name or arguments the model wrote |
| `next_request.run_finished` | run ID, claim number, outcome, failure code, model attempts, tool executions, latency ms, estimated cost (empty when the usage of any attempt is unknown or incomplete), known cost, number of attempts with unknown cost |
| `next_request.approved` / `.rejected` | run ID, claim number, intake confirmed (if flagged), reason recorded (yes/no; not the text) |
| `next_request.review_refused` | run ID, claim number, reason (`stale`, also for a replaced draft or a run without one; `expired`; `already_reviewed`; `intake_not_confirmed`; `not_authorized`). For `not_authorized`, `next_request.denied` is written too; the run ID is empty if no such run exists |

**One run ID links everything (W3-CR23).** Both `tool_call` records, the `model_call` records, the draft and the approval or rejection carry the same run ID, so any draft can be traced back to the two tool calls behind it.

This covers W3-CR13: every tool execution, allowed or denied, has run ID, tool name, timestamp, authorization result, execution status, latency and actor ID. Security stops are recorded, and an unexpected tool request in the model's reply is recorded with the same fields. The AI platform administrator confirmed the cost and logging approach only. A record written later by the NR-08 recovery has the same fields and `recovered: true`; it holds only what the run's row holds, a value that was never stored is empty, and its timestamp is the time of writing (`run_finished` adds `occurred_at`, also when the end of a run was stored later). A `model_call` or `run_finished` with `late: true` replaces an earlier record of the same run, because a result arrived after the run was closed; the earlier record stays and the newest one counts. A request without any session (401) has no actor and is recorded in the technical log only. If an audit write fails, the run stops (`audit_failed`) and the user is not told the attempt was recorded. The System page lists the 50 most recent audit rows; a complete trace stays available by run ID on the claim page and in the database.

## 5. Identity and the local role picker

**W3-CR22 (actor ID from an authenticated, signed-in session) is not met by this application.** It is not represented as met.

**Proposed exception (W3-WA12), pending the AI platform administrator's confirmation:** for the synthetic local prototype and its demo only, the local role picker serves as simulated identity. Audit records then show the chosen role's actor ID, labelled in the documentation as simulated. The exception does not cover real users, real data or any deployment; there, W3-CR22 must be met first (spec pending decision 2).

| Fact | Evidence |
|---|---|
| The role switcher is a local convenience, not authentication | [roles-and-security.md](../roles-and-security.md#local-session-model) |
| No credentials: anyone who reaches the app can choose any actor, including the adjuster | `POST /session` in [app/routes/web.py](../../app/routes/web.py) |
| The cookie holds the raw actor ID with no signature; signing it would not help while `/session` accepts any actor | [app/auth.py](../../app/auth.py) |
| The form token is a static HMAC per actor and the secret has a hard-coded default | [Week 1 assessment](../week-01/assessment.md), S3 |
| 8-hour cookie, no rotation, revocation or server-side session | `set_session` in [app/routes/web.py](../../app/routes/web.py) |

Consequence: the audit actor ID is the role that was chosen, not a verified person. Week 3 builds one trusted actor boundary (NR-03) that every route, tool execution, the save step, review and audit use, and never takes an actor from forms or model output. A real identity mechanism would replace only that boundary; it is a separately estimated change if the administrator requires it for Week 3. NR-03 adds this limitation to [roles-and-security.md](../roles-and-security.md).

## 6. Partner-intake review flag

Validated against [app/legacy/fnol_v1.py](../../app/legacy/fnol_v1.py) and `fixtures/fnol_v1/surge_wind_event.jsonl`:

| Behaviour | Meaning for the flag |
|---|---|
| A repeat of the same submission ID with identical content raises `received_count`, not `conflict_count` | Retries do not raise the flag |
| The same submission ID with different content raises `conflict_count` and is refused; only two hashes are audited and the claim keeps the first version (RB-7731: the second call reports a sagging ceiling) | The flag means "a later submission differed"; the differing content is not kept |
| The hash is SHA-256 of the payload serialized with sorted keys, so key order and spacing do not count but any value difference does (`reportedBy`, a number sent as text) | It can fire for differences that do not matter |
| Out-of-order replays: whichever arrives first becomes the claim | Which version is newer is unknown |
| A follow-up sent with a new submission ID creates a separate claim with a count of 0 | Not detected |
| Replaying the same difference raises the count again | Read as yes or no, never as severity |
| The count never resets; adjusters do not see it today (only a total on the System page) | The flag stays until the intake model changes |
| Staff-entered claims have no submission row | Flag not applicable |

**States** (no schema change; read-only):

| Data | Flag | Reason code | Banner message |
|---|---|---|---|
| Claim not created by `fnol.bridge` and no submission row | Not applicable | - | - |
| Row present, integer 0 | Clear | - | - |
| Integer above 0 on any row for the claim | Raised | `count_above_zero` | "The partner sent a different version of this claim later. Check the intake details with the partner before relying on them." |
| Created by `fnol.bridge`, no row | Raised | `missing` | "The partner intake record for this claim was not found. Check the intake details before relying on them." |
| NULL, not an integer, or negative | Raised | `invalid` | "The partner intake record for this claim is unreadable. Check the intake details before relying on them." |
| Query error | Raised | `check_failed` | "The partner intake record could not be checked. Check the intake details before relying on them." |

Missing or invalid is never read as "no conflict". With several rows for one claim, a count above 0 comes first, then an invalid one.

**Effects:** banner in the panel; intake-derived details withheld from the tools; Approve needs "I reviewed the partner intake"; the flag state and reason are part of the fingerprint and the explanation snapshot. **Never:** a change of claim status, an input to any claim decision, a change to which requests are offered or selected, or a write to `fnol_submissions`.

**Recording the activation:** the flag is evaluated each time the assigned adjuster opens the claim, before and independently of the rule outcome. A raised flag is recorded in the business audit even when no AI run starts: decided or ready claims, internal-only outcomes, manual review, unapproved rules, AI unavailable, or no draft requested.

- One activation record per claim and reason, checked and written in one short transaction, so refreshing the page does not add records. A repeat opening only reads. Each single wait for a database lock ends after 500 ms; a first opening can meet two, one to start the write and one to commit it. A different reason later adds its own record.
- Access is decided after any such wait, not before, and role and assignment are read in one transaction: if the claim was reassigned or the role changed meanwhile, nothing is recorded and the whole panel is left out. No transaction is held while the page is rendered, so a change made after this last check takes effect at the next request. Every later protected operation checks access again.
- Each run on a flagged claim adds its own record with the run ID.
- If the activation record cannot be written, access is read again. While it is confirmed, the flag stays raised, the banner is still shown, a technical-log warning (pseudonym only) is written, and the write is tried again the next time the claim is opened. At run start, an audit failure stops the run (section 4).
- Limitation: a claim its assigned adjuster has not opened has no activation record yet. The existing `fnol_v1.conflict` audit row, written at intake, still records the conflict itself.

**Assumptions:** a claim created by the `fnol.bridge` actor is partner intake (W3-WA10). The existing `fnol_v1.conflict` audit row is left unchanged with the intake model.

## 7. Known limitations

- Identity (section 5): simulated in the prototype.
- The phrase-catalog test uses word lists; it protects only approved text, which the claims manager also reviews.
- The cost ledger charges each attempt's worst case, so it overstates spend; actual cost is reported per run.
- Deletion covers the live database only (section 3).
- The claim page fails when a frozen coverage snapshot is unreadable; pre-existing, not fixed in Week 3 ([architecture section 9](architecture.md#9-failure-modes-and-recovery)).
- The intake flag is a yes/no signal with the limits in section 6.

## 8. Untrusted data and prompt injection

- Claim and evidence text is untrusted. None of it reaches the model: tool results are enumerated values only. The panel shows evidence titles, escaped, to the assigned adjuster only.
- The submitted document selection is untrusted input: the server accepts only an approved line that is offered on that claim at that moment.
- Instructions travel in the system field; tool results travel in the user message as data.
- The model has no tools: it cannot name a claim, pass arguments or cause anything to run. The application runs the two tools, and the server authorizes each one before it runs ([architecture section 4](architecture.md#4-tool-execution-server-side-authorization)). Any tool request in the model's reply, even beside a valid answer, ends the run as a security stop: the Week 3 response parser checks for it before extracting text, discards the whole reply, and the event is recorded ([architecture section 4](architecture.md#4-tool-execution-server-side-authorization)). This is how W3-CR7 and W3-CR8 are met (W3-CR23, W3-CR24).
- The model's final answer is IDs only, validated against the approved catalog; the note shown is rendered by the server from approved text and escaped. Nothing the model writes is shown.
- Tests put instruction-like text and markup in evidence titles, bodies and categories, and in the loss type, and show the model payload is unchanged and the run unaffected.

## 9. What the assistant never does

It never sends a request, approves or denies a claim, changes claim status, writes evidence, changes access, or calls a tool on another claim. Approval records the adjuster's acceptance of the text only.
