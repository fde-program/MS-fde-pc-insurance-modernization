# ADR 0008: The next-request assistant

Status: proposed (Week 3). The claims manager approved the tickets on 2026-12-22; the business rules and wording are still pending

## Context

Adjusters work out by hand which one item is missing before each customer request. The claims operations director asked for an assistant that identifies that item and drafts the next-step request, while adjusters keep every decision and the assistant never gains access. The client technical lead asked for one assistant with two read-only tools; the security engineer asked to see the server check after each tool request is parsed; the claims manager asked for a visible approval step and a reason on rejection. The AI platform administrator set 95 of 100 claims answered within 2 minutes, a few cents per claim, and traceable tool calls, and we committed to recording an authenticated actor ID.

An earlier draft of this ADR used model-requested tools in a bounded loop. It was replaced before any code was written, because both tools are always needed, neither depends on the other's result, and rules already choose the item. Neither a loop nor model-requested tools is explicitly mandatory in the engagement material; the trade-offs are in the [spec](../week-03/spec.md#22-training-guidance-and-trade-offs).

ADR 0002 keeps claim decisions with people. ADR 0006 bounds the Claim Brief (no tools, nothing stored); it applies to the Claim Brief and is unchanged. ADR 0007 decision 7 routes Bedrock calls through the FDE gateway when a bearer token is present and leaves the Week 1 Claim Brief behaviour unchanged when neither token nor gateway is set; Week 3 requires the gateway for every assistant call.

Requirements: [Week 3 spec](../week-03/spec.md). Design: [architecture](../week-03/architecture.md).

## Decisions

1. **Rules pick, the model drafts.** Ordinary code finds the gaps and selects at most one customer item from a versioned decision table whose items state applicability, satisfaction, priority and wording. Evidence counts never pick an item.
2. **Customer drafting needs an approved rule and approved wording.** Each customer-facing rule is off until the claims manager approves it.
3. **One assistant, one model call.** Amazon Nova Lite through Bedrock Converse and the FDE gateway only, reusing the existing gateway class. The model is offered no tools; there is no loop. A short live check confirms the structured call through the gateway; if it fails, AI drafting stays off and the rule results still work.
4. **Two read-only tools run by the application.** `get_claim_snapshot` and `list_claim_evidence` are both required and are called directly by Python in a fixed order, bound to the run's claim, and return enumerated, bounded fields only. No claim free text, amount, name or identifier reaches the model.
5. **One trusted actor boundary; authorization before every tool runs.** Every route, each tool execution, the save step and review resolve the actor through one server-side function and check permission and claim assignment, re-read from the database. Both tools run with the adjuster's own permissions, never a service or elevated identity. The actor never comes from the model or forms.
6. **Security stops produce nothing.** An unauthorized tool execution is blocked before it runs and ends the run: no model call, no draft, no fallback text. It is recorded and never retried. An unexpected tool request in the model's reply is a security stop too, even beside a valid answer: the Week 3 response parser checks for it before handling other stop reasons or extracting text, discards the whole reply, and nothing runs. The existing parser keeps only text blocks and would miss it, so Week 3 adds the check for its own calls; the Claim Brief is unchanged.
7. **Both tools before the model.** The model is called only after both tools executed successfully in the run, so no draft can exist without them. One run ID links both tool calls to the draft.
8. **ID-based drafting, rendered by the server.** The model's final answer is the item ID, one approved opening ID and up to two approved closing IDs. The server validates the IDs and renders the note from the approved phrase catalog and the selected rule's item description. The model never writes customer-facing text, so amounts, deadlines, decision language, personal details and other documents cannot appear; a test checks every possible rendering. No repair call. The adjuster's approval stays mandatory.
9. **Bounded execution with simple accounting.** 45 s per run, 2 tool executions, 1 model call with at most 1 retry (existing transient fallback reasons only) and size caps. The caps bound the cost per run, and AI drafting does not start unless they cost at most USD 0.01 at the configured prices. Each attempt is charged at its worst case to a per-claim ledger (USD 0.05) in a short transaction before it starts; there is no reservation or settlement, so the ledger can only overstate spend. Run start and the one-active-run check are one transaction.
10. **Week 2 policy search is not connected.** What is missing comes from claim records and rules, not policy wording; Week 2 no-match behaviour is deferred; another tool adds cost and injection surface.
11. **Human decision, nothing sent.** Approve records acceptance only; reject requires a reason. Approval never changes claim status or sends anything. No fallback templates and no editing in version 1.
12. **Stale and cross-claim protection; explanation kept.** One versioned fingerprint is checked at save and at review; a run is reviewable only through its own claim; the run stores a minimal explanation snapshot so the "why" shown with a draft does not drift.
13. **No long-term memory.** Working memory lives for one request; nothing persistent is sent to the model again.
14. **Two audit channels.** Business audit records in the append-only `audit_log` (claim number, never personal details) for the technical lead; technical and access logs with a keyed pseudonym or templated path only.
15. **Retention by deletion of assistant data.** Draft text and reasons deleted at 90 days and run rows at 1 year, with secure delete, at start-up and by a scheduled command. Audit rows are not deleted. Periods are working assumptions.
16. **Partner intake flag for human review only.** A positive, missing or invalid `conflict_count` raises the flag with a reason; the activation is recorded in the business audit when the assigned adjuster opens the claim, whether or not an AI run starts (once per claim and reason, plus once per run); it withholds intake details from the model and requires confirmation at approval, and never affects status, decisions or rule selection.

## Alternatives considered

- **Model chooses the missing item:** rejected; it would make the business decision non-deterministic and unauditable.
- **Model-requested tools in a bounded loop (the earlier draft):** shows model-driven tool use, but adds calls, latency, cost, an unverified gateway feature and a larger attack surface, and changes neither the item nor the note. Reconsider if a future tool's need or input depends on an earlier result.
- **Free-form drafting with word-list checks only:** rejected; paraphrases slip through.
- **Model-written text checked against an approved grammar:** safe, but needs a sentence parser and a long list of checks; IDs give the same result with less code.
- **Reservation and settlement of cost per run:** exact, but needs settlement, abandoned-run charging and worst-case handling for unknown usage; charging the worst case before each attempt is simpler and never under-counts.
- **Deterministic assembly with no model:** cheaper and equally safe, but there would be no AI drafting step, which is part of the request; the phrase catalog keeps that option open.

## Consequences

- Without approved rules, no customer draft exists; the panel still shows the rule results, so the desk gets value without AI.
- The model has almost nothing to misuse: no tools, no claim free text in, no shown text out. Its contribution is small in version 1: it picks an opening and closings. The value comes from the rules, the evidence shown and the ready note.
- This is a deterministic workflow with one AI step, not an autonomous agent. It does not demonstrate model-driven tool choice or multi-step reasoning.
- Confirmations: the client technical lead confirmed that application-run tools meet the two-tool requirement (W3-CR23); the security engineer confirmed the design meets her expectations provided both tools use the adjuster's permissions (W3-CR24); the AI platform administrator confirmed the cost and logging approach only. Acceptance as Week 3 training work is still an assumption (W3-WA13). The claims manager approved the tickets on 2026-12-22, but no business rule yet.
- The per-claim ledger overstates spend by design; actual cost is stored per run for reporting.
- The audit actor is the local role picker's choice, not an authenticated person; W3-CR22 is not met. Simulated identity is proposed for the synthetic prototype only, pending the AI platform administrator's confirmation ([security section 5](../week-03/security-privacy.md#5-identity-and-the-local-role-picker)).
- One request can take up to 45 s; the typical time is measured, not assumed.
- Two new tables; no new infrastructure, worker or framework.
