# Week 3 workflow diagrams

Two versions, as the training requires: **A** is the detailed technical workflow for the repository; **B** is the business-friendly version for the Monday demo. Details behind each step: [architecture](architecture.md).

## A. Detailed technical workflow

Legend: `[D]` deterministic code, `[M]` model call, `[T]` server tool execution, `[H]` human decision. `--x` stop with no draft and no fallback text. `--~` stop with "no AI draft" and the recorded facts shown. `(A:...)` business audit event; `(L)` technical log line (pseudonymized). The path is fixed: the application runs both tools, then calls the model once. The model is offered no tools; a tool request in its reply is a security stop.

```text
[H] Adjuster opens the claim page
 |
[D1] Trusted actor boundary (every route below repeats it)
 |    session actor (local role picker = simulated identity, NOT authenticated;
 |    W3-CR22 unmet; proposed prototype exception W3-WA12)
 |    -> permission draft_next_request -> claim exists -> actor is the assigned adjuster
 |    --x fail when only opening the claim page: the page opens without the panel;
 |        no denial recorded (proposed, open with the security engineer)
 |    --x fail on a direct assistant request: 401 / 403, no claim data, no draft
 |                                                       (A:next_request.denied {reason})
 |
[D2] Read records (read-only) and compute canonical facts
 |    status, frozen coverage (coverage_view), full evidence set, intake flag
 |    intake flag: count > 0 | row missing | value invalid | check failed => RAISED
 |    raised: banner + activation record NOW, whatever D3 decides and with no run
 |      (once per claim and reason)     (A:next_request.intake_flag {claim, reason})
 |    fingerprint F0 (fp1) = hash(status, evidence, coverage availability, flag, line+version)
 |
[D3] Decision table v0.4 -> evidence on file, internal steps, requests offered
 |    show every evidence record first; nothing is called missing or recommended
 |    A  driver statement waiting for review -> internal follow-up offered
 |    B  statement (B1) or repair estimate (B2) -> offered on every open claim
 |    --~ decided / ready for decision: "No request needed"
 |    --~ unreadable coverage / unclassified evidence / unexpected status: "Manual review"
 |    --~ line not approved: "Pending approval", no selection control
 |    each of these: no button, no run, 0 model calls
 |    (a raised intake flag was already recorded at D2)
 |
[H] Adjuster chooses the internal follow-up (A), or SELECTS a document (B1 or B2)
 |    -> presses "Prepare draft" (POST). Selecting is not approving: see H8
 |
[D4] Start the run (one BEGIN IMMEDIATE transaction)
 |    actor boundary again + form token -> recompute D2/D3
 |    -> selection is an approved line still offered on this claim?  --~ no: refused, no run
 |    -> no RUNNING run younger than 90 s for the claim -> cooldown 15 s
 |    -> AI configured, gateway set, worst-case run cost <= USD 0.01
 |    --~ busy / cooldown / budget used / AI unavailable: rule results only
 |    run row RUNNING, explanation snapshot stored
 |            (A:next_request.run_started) (A:next_request.intake_flag {+ run ID}) (L)
 |
[D5] Run both tools, always in this order (working memory starts; 45 s deadline armed)
 |    1. get_claim_snapshot      2. list_claim_evidence
 |    for EACH tool, BEFORE it runs:
 |      actor (trusted boundary) still permitted and assigned? (re-read from the database)
 |      claim = the run's claim, bound by the server
 |      --x not authorized: SECURITY STOP, tool not run, never retried
 |            (A:next_request.tool_call {denied, reason}) (A:next_request.security_stop)
 |    [T] read-only projection: enumerated fields only, at most 20 evidence items,
 |        intake details withheld if flagged    (an empty evidence list is NOT an error)
 |            (A:next_request.tool_call {allowed, status, latency, actor})
 |      --~ database error: tool_failed        --~ audit write fails: audit_failed
 |    any stop here: second tool not run, model NOT called, nothing charged
 |
[D6] Build the prompt: instructions + item ID + phrase catalog + the two tool results
 |    no names, claim numbers, amounts or claim text; at most 6,000 characters
 |    before each attempt: >= 25 s left? ledger total + worst case <= USD 0.05?
 |      then the worst case is charged to the claim (short transaction)
 |    --~ no time / budget used: no AI draft
 |
[M]  ONE model call, no tools offered                (A:next_request.model_call)
 |    throttled / service error / connection failure: 1 retry, after 1-2 s
 |    --~ timeout / outage / access denied / bad response: no AI draft
 |
[D]  Check the reply for a tool request FIRST, before other stop reasons or any text
 |      --x any tool block, or stop reason tool_use, even beside a valid answer:
 |          SECURITY STOP, whole reply discarded, no tool run, never retried
 |            (A:next_request.security_stop {unexpected_tool_request})
 |    then extract the text: {item_id, lead_id, closing_ids}
 |
[D]  Validate (IDs only; the model writes no customer text)
 |    V1 shape -> V2 item = selected line, line approved
 |    -> V3 the exact ID combination of that line's approved text
 |    --~ any check fails: no AI draft, failed check named (no repair call)
 |    render: the approved text of the SELECTED LINE, word for word
 |
[D7] Save (one short transaction; working memory discarded after this step)
 |    run still RUNNING and the claim's newest? actor still permitted and assigned?
 |    V4 facts re-read: fp == F0?
 |    --~ newer run / access lost / facts changed: no draft
 |    older open draft SUPERSEDED -> DRAFT saved; actual cost stored for reporting
 |                                                  (A:next_request.run_finished) (L)
 |
[H8] Adjuster reviews: recorded facts and owners | AI draft (not sent) | trace
 |    -> Approve: [D] one transaction: actor boundary; still DRAFT? under 7 days?
 |                 facts == F0? run belongs to this claim?
 |                 flag raised -> "I reviewed the partner intake" confirmed?
 |                 => APPROVED. Nothing sent. Claim status unchanged. (A:next_request.approved)
 |    -> Reject + reason (required, non-blank after scrubbing): same checks except the
 |                 intake confirmation => REJECTED                    (A:next_request.rejected)
 |    --x stale / expired / already reviewed / other claim's run / access lost /
 |        missing confirmation: refused, nothing changes  (A:next_request.review_refused)
 |
[D9] Retention: on start-up and by the scheduled purge command
      draft text and reasons deleted at 90 days; run rows at 1 year; secure delete.
      Audit rows are append-only and kept. Cost ledger kept with the claim.  (L)
      A RUNNING row older than 90 s is shown as "did not finish" and can never save.
```

**Memory lifecycle on this diagram:** working memory (tool results, prompt, answer) exists from D5 to D7 inside one request. Persistent state is written at D4 (run, snapshot), before each attempt (ledger), at D7 and at H8. Nothing persistent is ever sent back to the model.

## B. Business-friendly workflow (Monday demo)

```mermaid
flowchart TD
    A[Adjuster opens a claim] --> B[The system checks the claim records using approved rules - no AI]
    B -->|Claim decided or ready for decision| C[No request needed]
    B -->|Records unclear or wording not approved| E[Manual review or pending approval]
    B -->|Open claim| V[The adjuster sees the evidence already on file]
    V -->|A driver statement waits for review| D[Internal follow-up for the evidence reviewer]
    V -->|The customer needs to send something| P[The adjuster selects the document: statement or repair estimate]
    D --> F[Adjuster asks for a draft. The system checks access and reads the claim with two read-only tools]
    P --> F
    F -->|Access is not allowed| S[Stopped. Nothing drafted. The attempt is recorded]
    F --> M[The AI picks from approved phrases - one call]
    M -->|The AI unexpectedly asks for a tool| S
    M --> G[Automatic checks, then the system writes the note from approved wording]
    G -->|Fails a check| H[No AI draft - the recorded facts are shown]
    G -->|Passes| I[Adjuster approves or rejects with a reason]
    I --> J[Nothing is sent. Claim status does not change. Every step is recorded.]
```
