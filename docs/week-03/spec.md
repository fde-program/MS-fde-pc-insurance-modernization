# Week 3 spec: next-request assistant

Status: version 4, prepared 2026-12-22. The claims manager approved tickets NR-01 to NR-10 on 2026-12-22 and the revised NR-04, NR-08 and NR-09 on 2026-12-23 ([approval record](../tickets/README.md#week-3-approval-record)); the review workflow is confirmed; scenarios A, B1 and B2 of [decision table](decision-table.md) version 0.4 have the claims manager's business agreement (email, 2026-12-22, 17:15) but are not switched on in the normal application, so there is no drafting there; activation for a synthetic demo is covered separately by [NR-11](../tickets/NR-11-enable-scenarios-for-synthetic-demo.md), whose ticket the claims manager approved on 2026-12-23 (email); the activation of each line for that demo is approved with the same date. Implementation has started; ticket status is in the [ticket index](../tickets/README.md#week-3-tickets). Version 2 applied an independent architecture review; version 3 a simplification review; version 4 replaces model-requested tools and the agent loop with two tools run by the application and one model call (W3-CR23). Design: [architecture](architecture.md), [decision table](decision-table.md), [workflow diagrams](workflow.md), [security, privacy and retention](security-privacy.md), [evaluation plan and demo](evaluation-plan.md), [user stories](user-stories.md), [ADR 0008](../adr/0008-next-request-assistant.md).

## 1. Problem

Adjusters compare coverage, evidence and claim status by hand before every customer request, just to work out which one item is still missing. The claims operations director asked for an assistant that looks at a claim, says what is missing and drafts the next-step request, on every claim, including the ones that arrive overnight from roadside and agency partners. On 2026-12-22 the director confirmed how this is met in this version (W3-CR25): the adjuster chooses which document to request, and the assistant prepares it. The business outcome is less investigation effort with the same accuracy; a drafted note that asks for the wrong item is a failure even if it is well written.

The director also asked whether the assistant should send requests by itself once it is good enough. Section 6 answers that.

## 2. Requirements ledger

Four kinds of item are kept apart: confirmed requirements (a stakeholder or the engagement said so), engineering decisions (ours, recorded in ADR 0008), working assumptions (proposed by us, not approved) and pending decisions (waiting for a named owner). Numeric limits live in [architecture section 5](architecture.md#5-model-call-limits-retries-and-accounting); retention periods in [security section 2](security-privacy.md#2-data-inventory-storage-and-retention).

### 2.1 Confirmed requirements

| ID | Requirement | Source |
|---|---|---|
| W3-CR1 | The assistant looks at one claim, identifies the one item still missing and drafts the next-step request. How this is met is confirmed in W3-CR25 | Claims operations director |
| W3-CR2 | It suggests; adjusters decide. It never approves or denies a claim and never gives itself more access than it started with | Claims operations director |
| W3-CR3 | People can see what the assistant looked at | Claims operations director |
| W3-CR4 | It works on every claim, including overnight partner claims | Claims operations director |
| W3-CR5 | One assistant with two read-only tools | Client technical lead |
| W3-CR6 | A drafted request has a visible human approval step, and a rejection needs a reason | Claims manager |
| W3-CR7 | The assistant cannot grant itself a role; a server check runs after each tool request is parsed. Met by a server check before each tool runs (W3-CR23) | Security engineer |
| W3-CR8 | Unauthorized, unknown, malformed or other-claim tool requests are denied, and such a security violation ends the run with no draft and no fallback text. The rule applies to every tool execution and to any unexpected tool request in the model's reply, even beside a valid answer | Engagement direction (mandatory correction) |
| W3-CR9 | An AI draft is accepted only after both read-only tools executed successfully in that run | Engagement direction (mandatory correction) |
| W3-CR10 | At least 95 of 100 claims get an answer within 2 minutes | AI platform administrator |
| W3-CR11 | Cost of no more than a few cents per claim | AI platform administrator |
| W3-CR12 | Model choice is an engineering decision | AI platform administrator |
| W3-CR13 | Every tool call is traceable. Audit records hold run ID, tool name, timestamp, authorization result, execution status, latency and actor ID. Denied requests and security stops are recorded | AI platform administrator |
| W3-CR14 | No raw claim identifiers or personal information in technical logs | AI platform administrator |
| W3-CR15 | Least privilege and data minimization. The tickets state who can read drafts, rejection reasons and traces, where each kind of data is stored, and a concrete retention period marked as a working assumption | Security engineer |
| W3-CR16 | Partner intake: keep the intake data model. A positive `conflict_count` raises a human-review flag; a missing or invalid value also raises it and is never read as "no conflict". The flag never changes claim status or influences a decision. Flag activation and reason are recorded; the business audit record holds the claim number, activation and reason, with no policyholder details or legacy case references | Client technical lead |
| W3-CR17 | The tool-calling approach is delegated to engineering. Support for native tool calling is not confirmed and is no longer needed | Client technical lead |
| W3-CR18 | Five Week 2 improvements are deferred: pre-retrieval data-gap checks, no-match behaviour, ranked/related separation, selective reranking, adjuster relevance feedback. The missing-amount and no-decision-language safeguards must not be weakened | Claims operations director |
| W3-CR19 | Each ticket is one focused change and states who it helps, what changes for them and how we know it is done. Completed Week 2 tickets are not changed | Claims manager |
| W3-CR20 | Delivery: one Markdown file per ticket under `docs/tickets/`, each approved or sent back by the claims manager by email; spec, user stories and tickets; an answer on autonomous sending; pull request Thursday 2026-12-24 12:00 to the program's Codex review and the trainer's review (Friday is a day off); demo Monday 2026-12-28 on real claims, including an overnight partner claim. The director asked for tickets by Monday 2026-12-21 and the program shows Tuesday 2026-12-22; the first date was missed; the tickets were approved on the second | Claims operations director; program |
| W3-CR21 | Unauthorized claim access returns no claim data and generates no draft, and the denial reason is recorded | AI platform administrator (demo commitment); security engineer |
| W3-CR22 | The actor ID in audit records comes from an authenticated, signed-in session | AI platform administrator (our commitment) |
| W3-CR23 | Tools run by the application satisfy W3-CR5. Both tools are required, authorization happens before each call, and one shared run ID links the tool calls to the draft | Client technical lead (explicit confirmation) |
| W3-CR24 | The same design meets the security engineer's expectations, **provided both tools use the adjuster's permissions**; what is logged and who can read it is documented ([security section 4](security-privacy.md#4-business-audit-records-and-technical-logs)) | Security engineer (conditional confirmation) |
| W3-CR25 | Two scenarios meet the business need: an internal follow-up for a driver statement awaiting verification (A), and a customer request for a document the adjuster selects (B). The adjuster controls the recipient and nothing is sent automatically. The Monday demo shows the adjuster's view, approval and rejection, and an unauthorized claim access being denied | Claims operations director, 2026-12-22. The claims manager agrees with both and has confirmed the approve/reject workflow |
| W3-CR26 | The evidence already on file is visible to the adjuster, to help prevent duplicate requests | Claims manager, 2026-12-22 |
| W3-CR27 | Activating A, B1 and B2 needs a separate ticket; business agreement alone does not authorize it | Claims manager, 2026-12-23 |

**W3-CR22 is not met by the current application** ([security section 5](security-privacy.md#5-identity-and-the-local-role-picker)). Proposed exception (W3-WA12), pending the AI platform administrator's confirmation: the local role picker serves as simulated identity for the synthetic local prototype and its demo only. The requirement stays open for any other use.

### 2.2 Training guidance and trade-offs

**Mandatory and met:** two workflow diagrams, one detailed technical and one business-friendly ([workflow](workflow.md)).

**Applied:** deterministic rules and authorization in code, a model call only where needed, a schema for the model's answer, execution limits with bounded retries, a failure mode for every step, security enforced in code, explicit memory design, human approval and role-aware UI.

**Considered and not used:** a ReAct loop and tools requested by the model. The training material recommends considering them; neither is stated as mandatory. Here both tools are always needed, neither depends on the other's result, and rules choose the item, so the model would have nothing to decide.

| We gain | We give up |
|---|---|
| One model call per run instead of two or three: lower cost and latency (to be measured) | A demonstration of model-driven tool choice and multi-step reasoning |
| No dependency on a gateway feature nobody has confirmed | The label "autonomous agent": this is a deterministic workflow with one AI step |
| A smaller attack surface: the model is offered no tools, and an unexpected tool request ends the run | A live demonstration of a real model's tool request being refused; the demo shows a tool execution blocked by the server instead |
| Less code to build, test and explain | A ready-made loop if a later tool needs one |

The client technical lead has confirmed that this meets the tool requirement (W3-CR23), and the security engineer that it meets security expectations on one condition (W3-CR24). The AI platform administrator confirmed the cost and logging approach only. Whether it is acceptable as Week 3 training work is still an assumption (W3-WA13). Reconsider the design if a future tool's need or input depends on an earlier result.

### 2.3 Engineering decisions (ADR 0008)

| ID | Decision |
|---|---|
| W3-ED1 | Ordinary code decides which requests an approved decision table allows on a claim: an internal review follow-up, or a customer document that the **adjuster** selects. The system never calls a document missing or recommends one; the model only drafts the note |
| W3-ED2 | One assistant with one structured model call per run: Amazon Nova Lite through the FDE gateway only, reusing the existing gateway class; no tools offered to the model and no loop. The Week 3 response parser detects an unexpected tool request before extracting any text and ends the run as a security stop |
| W3-ED3 | Two read-only tools run directly by the application, in a fixed order, bound to the current claim and returning enumerated fields only; the model is called only after both succeed |
| W3-ED4 | Limits per run on time, attempts (one call plus at most one retry), prompt size and output tokens; a cumulative cost budget per claim, charged at worst case before each model attempt |
| W3-ED5 | ID-based drafting: the model answers with the item ID and approved phrase IDs only; the server validates them and renders the note from approved text. The model never writes customer-facing text, and there is no repair call |
| W3-ED6 | No fallback templates and no draft editing in version 1 |
| W3-ED7 | Customer drafting is switched off for every rule the claims manager has not approved |
| W3-ED8 | Nothing is sent; approval records the adjuster's acceptance only and never changes claim status |
| W3-ED9 | Storage: one runs table (with a minimal explanation snapshot), one per-claim cost ledger, and the existing append-only `audit_log` |
| W3-ED10 | Business audit records (database, technical-lead view) are kept apart from technical logs (stdout, pseudonymized, access-log paths templated) |
| W3-ED11 | Retention cleanup deletes assistant data on start-up and by a scheduled command; audit rows stay append-only |
| W3-ED12 | Week 2 policy search is not connected to the assistant |
| W3-ED13 | One trusted actor-resolution boundary is used by every route, tool execution, save, review and audit |

### 2.4 Working assumptions (not approved)

| ID | Assumption | Owner to confirm |
|---|---|---|
| W3-WA1 | Scenarios A and B of the [decision table](decision-table.md#3-scenarios-a-and-b-business-agreement-confirmed-not-switched-on): business agreement confirmed by email, 2026-12-22, 17:15; not switched on. Mandatory items, automatic replacement and priority ([section 4](decision-table.md#4-not-approved-switched-off)) are not approved, switched off and not built | Claims manager |
| W3-WA2 | The three exact texts A, B1 and B2 ([decision table section 7](decision-table.md#7-approval-requested-from-the-claims-manager)): business agreement confirmed by the same email; not switched on | Claims manager |
| W3-WA3 | The recipient is not confirmed by the system; drafts say so and the adjuster decides who receives the request | Confirmed 2026-12-22 (W3-CR25) |
| W3-WA4 | Only the claim's assigned adjuster can generate, read and review drafts; access ends on reassignment | Security engineer |
| W3-WA5 | Visibility and retention periods ([security section 2](security-privacy.md#2-data-inventory-storage-and-retention)) | Security engineer |
| W3-WA6 | Budgets: USD 0.05 per claim over the claim's life; per run, the token caps must cost at most USD 0.01 at the configured prices, or AI drafting does not start | AI platform administrator |
| W3-WA7 | W3-CR10 is reported two ways: eligible drafting performance and complete workflow performance ([evaluation section 4](evaluation-plan.md#4-metrics-and-thresholds)) | AI platform administrator |
| W3-WA8 | "Raw claim identifier" means `JVM-*` numbers, `AS400-*` references, policy numbers and partner submission IDs; a keyed pseudonym is allowed in technical logs | AI platform administrator |
| W3-WA9 | Gateway rate limits and timeouts are unknown; our limits are set without them | AI platform administrator |
| W3-WA10 | A claim created by the `fnol.bridge` actor is partner intake ([security section 6](security-privacy.md#6-partner-intake-review-flag)) | Client technical lead |
| W3-WA11 | The published Nova Lite on-demand price applies to the `us.` cross-region inference profile (not verified, [operations](../operations.md)) | AI platform administrator |
| W3-WA12 | **Proposed exception:** the local role picker is accepted as simulated identity for the synthetic local prototype and its demo only; W3-CR22 stays open for real users, real data and any deployment | AI platform administrator |
| W3-WA13 | A deterministic workflow with one AI step, without a loop or model-requested tools, is acceptable as Week 3 training work (section 2.2) | Program trainer |
| W3-WA14 | Gateway-level structured output enforcement for Nova Lite has not been confirmed. The implementation relies on explicit prompt instructions and strict application-level JSON validation. Invalid responses are rejected. Source: Theo Lindgren, client technical lead, 2026-12-22, who could not settle this and asked for it to be recorded as a working assumption. Separate from W3-CR17, which is about native tool calling | Open: the client technical lead cannot confirm it |

### 2.5 Pending decisions

| # | Owner | Decision | Effect until answered |
|---|---|---|---|
| 1 | Claims manager | Business agreement with A, B1 and B2 is confirmed (W3-WA1, W3-WA2). The original tickets were approved on 2026-12-22 and the revised NR-04, NR-08 and NR-09 and the [NR-11](../tickets/NR-11-enable-scenarios-for-synthetic-demo.md) ticket on 2026-12-23. The activation of each line for the synthetic demo (W3-CR27) is approved, dated 2026-12-23. Operational use is not requested | In the normal application no draft of any kind is generated; the panel shows "Pending approval" |
| 2 | AI platform administrator | **Identity (W3-CR22):** confirm the proposed prototype exception W3-WA12, or name the identity mechanism Week 3 must use | Built under the proposed exception, with the trusted actor boundary (NR-03); reported as not met; another mechanism would be a separately estimated change |
| 3 | AI platform administrator | Definition of "answer" for W3-CR10; the period behind "a few cents per claim"; budgets and worst-case charging; identifier definition; rate limits (W3-WA6 to W3-WA9, W3-WA11). Also whether the demo item "unauthorized tool request blocked" may be shown as a tool execution blocked by the server, since the model is offered no tools | Built and reported as proposed |
| 4 | Security engineer | Assigned-adjuster rule and access after reassignment, visibility, retention, and how Week 3 audit rows fit the append-only audit log (W3-WA4, W3-WA5). The confirmation in W3-CR24 does not cover these | Built as proposed; audit rows are never deleted |
| 5 | Client technical lead | Partner identification when a submission row is absent; whether the intake acknowledgement is an adequate review step | Built with the assumptions as stated |
| 6 | Claims operations director | Delivery expectation (section 8); whether "see what it looked at" needs a director view or an authorized demonstration; the business-success measure (for example investigation time); whether "unauthorized claim access" in the demo means the assistant on that claim or the claim page itself, which every role can open today | Adjuster-visible trace and explanation; engineer-measured walkthrough only |
| 7 | Program trainer | Whether a fixed workflow with one AI step is acceptable for Week 3, given the trade-offs in section 2.2 | Built under W3-WA13; trade-offs stated in the delivery |

## 3. Proposed solution

A deterministic workflow with one bounded AI step and a human decision. Details: [architecture](architecture.md); diagrams: [workflow](workflow.md).

1. **Recorded facts and rules (code).** On the claim page, the assigned adjuster sees the evidence already on file, any internal step with who acts, and the requests the decision table allows, without AI. Decided, unclear and unapproved cases stop here. For a customer request the adjuster selects the document; nothing is preselected or recommended.
2. **Run start (code).** "Prepare draft" appears only for an approved request: the internal follow-up, or the document the adjuster selected. The server checks the selection, resolves the actor, checks permission and assignment, and creates the run in one transaction (one active run per claim).
3. **Tools (code).** The application runs both read-only tools in a fixed order. Before each one, the server re-checks the actor's permission and claim assignment; each execution is audited. If either is refused or fails, the run ends: no model call and no draft.
4. **Draft (one AI call, then code).** The model gets fixed instructions, the item ID, the approved phrase catalog and the two enumerated tool results, and answers with IDs only. The attempt is charged to the claim's budget before it starts. The server first checks the reply for a tool request, before reading its text; if there is one, the run stops for security with no tool run and no draft, even if the answer is otherwise valid. Then it checks the IDs, renders the note from approved text, and saves it only if the facts and the adjuster's access still hold.
5. **Human decision.** The adjuster approves or rejects (reason required). Nothing is sent; claim status is unchanged.

## 4. Scope

**In scope:** NR-01 to NR-11 ([index](../tickets/README.md#week-3-tickets)).

**Preserved unchanged:** the Claim Brief (Week 1) and the policy-wording panel (Week 2), including privacy safeguards, missing-amount handling, citation accuracy and the no-decision-language notice; the FNOL v1 contract and intake data model; pinned files. Required regression outcome: every existing test passes without modification.

**Out of scope:**

| Excluded | Reason |
|---|---|
| Sending requests, changing claim status, approving or denying claims | W3-CR2, ADR 0002; section 6 |
| Week 2 policy search inside the assistant | ADR 0008 decision 10 |
| The five deferred Week 2 improvements | W3-CR18 |
| Fallback templates and draft editing | W3-ED6 |
| A repair call for an invalid model answer | W3-ED5; proposed separately only if the evaluation shows the need |
| Storing `reportedBy` or resolving partner conflicts | W3-CR16, ADR 0004 |
| A new identity mechanism | Pending decision 2; estimated separately if required |
| Tools requested by the model, and an agent loop | Not needed: both tools always run (section 2.2); reconsider only if a future tool's need or input depends on an earlier result |
| Deleting audit rows | Audit log is append-only ([architecture](../architecture.md)); pending decision 4 |
| The existing failure of the claim page when a frozen coverage snapshot is unreadable | Pre-existing defect ([security section 7](security-privacy.md#7-known-limitations)); the assistant's own functions handle it |

## 5. Partner claims: who reported it and who receives the request

The partner bridge stores the claim as created by the system actor "FNOL Partner Bridge". The payload's `reportedBy` value is not stored (ADR 0004), so the app cannot say which partner or person reported it, nor who should receive a request. Drafts say "Recipient not confirmed" and the adjuster decides (W3-WA3).

## 6. Should the assistant send requests by itself? Not in this version

Recommendation: no automatic sending in Week 3; revisit only with evidence.

- **Customer impact:** a wrong or duplicate request reaches a policyholder and cannot be taken back.
- **Accountability:** today a named adjuster approves each request. With automatic sending the system would act without a person, and the audit trail would record a model's choice. The current actor ID is also not authenticated (W3-CR22).
- **No approved rule says what a claim needs:** the adjuster chooses the document; mandatory-item rules are not approved.
- **Recipient unknown:** partner claims do not record who reported them.
- **No evidence yet:** acceptance rates and error types have not been measured on real use.

Before reconsidering, we would need approved rules and wording, authenticated identity, a confirmed recipient source, a measured period of adjuster approvals with a high accept-without-change rate and no unsafe drafts, a defined undo and complaint path, and the director's and security engineer's written agreement.

## 7. Evaluation

Offline evaluation (scripted models, independently written expected outcomes) and live evaluation (real model through the gateway, run by the delivery engineer) are kept separate. Business correctness is measured, not only draft delivery. Thresholds, scenarios and the Monday demo: [evaluation plan](evaluation-plan.md). No target is reported as met without its measurement.

## 8. Delivery plan, estimate and critical path

Per-ticket estimates are in the [ticket index](../tickets/README.md#week-3-tickets). **Total for NR-01 to NR-10: 30.5-42.5h** (version 3: 36-50h), plus 1-3h of manual live checks. NR-11 adds 2-3h. The hours are judgement, not measured: hand-engineering effort for one engineer, used to size and compare tickets. They are not elapsed time. Not included: a new identity mechanism, gateway troubleshooting, and waiting time for approvals.

Dependency graph (one engineer, so the chain below is also the critical path):

```text
approval -+-> NR-02 structured model call -------------------------+
          |                                                      v
          +-> NR-03 -> NR-04 -> NR-05 -> NR-06 -> NR-07 -----> NR-08 -> NR-09 -> NR-10 -> delivery PR, demo

NR-03 actor boundary, NR-04 rules and panel, NR-05 run and budget, NR-06 intake flag,
NR-07 tools, NR-08 draft run, NR-09 review panel, NR-10 evaluation and demo
```

NR-11 (activation for the synthetic demo) follows NR-09. Its ticket was approved on 2026-12-23; each line also needs its own activation approval before it is enabled. NR-10 does not depend on it.

NR-02's live check runs early, so a gateway problem is found before NR-08 needs it; it does not block NR-03 to NR-07. Evaluation cases and fixtures for NR-10 can be written early.

| When | Work |
|---|---|
| Tue 2026-12-22 | Documentation and tickets prepared for the claims manager |
| After approval | The chain above, with NR-02 and its live check early |
| Thu 2026-12-24, 12:00 | Requested: review-ready pull request from `dev` to the fork's `main` |
| Mon 2026-12-28 | Demo |

**Schedule risk:** from an approval on Wednesday morning to Thursday noon there are about 14-18 working hours, less than the hand-engineering effort above. Whether the full scope is review-ready by then depends on when approval arrives, how the code is produced, and the time for review of each pull request, the live checks and the demo rehearsal. No change to the date has been agreed. The scope is not reduced to fit. Work proceeds in dependency order so that whatever is merged is complete and tested, and the Thursday pull request states exactly what is and is not done. If the full scope will not be ready, how to handle it is for the claims operations director to decide (pending decision 6).

## 9. Risks

| Risk | Mitigation |
|---|---|
| A, B1 or B2 not switched on | No draft for that line; the panel still shows the rule results; the demo uses the recovery conditions in [evaluation section 5](evaluation-plan.md#5-monday-demo) |
| A document is requested that the claim does not need, or twice | The adjuster selects it, with the evidence already on file shown beside the choice, and approves the draft separately; unclear records go to manual review |
| Identity requirement unmet | Stated as not met; simulated identity proposed for the prototype only; one actor boundary ready for a real mechanism |
| The structured call fails through the gateway | Checked early (NR-02); AI drafting stays off; the rule panel works |
| The program trainer does not accept a workflow without model-requested tools | Documented as W3-WA13; the client technical lead and security engineer have confirmed the design; NR-02, NR-07 and NR-08 would change and be re-estimated; NR-03 to NR-06 stay as they are |
| Gateway throttling (Week 2 saw 229 throttled attempts in 560 calls, [findings](../week-02/findings.md)) | Retry only positively transient errors, once per run; paced live evaluation; disclosed |
| The model adds unapproved content | It cannot: it answers with IDs and the server renders approved text; human approval |
| Stale, reassigned or cross-claim approval | Fingerprint and authorization re-checked at save and review; a run is reviewable only through its own claim |
| Schedule | Section 8 |
