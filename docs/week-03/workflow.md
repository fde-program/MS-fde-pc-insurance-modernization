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
 |    --x fail: panel not rendered / 401 / 403, no claim data, no draft
 |                                                       (A:next_request.denied {reason})
 |
[D2] Read records (read-only) and compute canonical facts
 |    status, frozen coverage (coverage_view), full evidence set, intake flag
 |    intake flag: count > 0 | row missing | value invalid | check failed => RAISED
 |    raised: banner + activation record NOW, whatever D3 decides and with no run
 |      (once per claim and reason)     (A:next_request.intake_flag {claim, reason})
 |    fingerprint F0 (fp1) = hash(status, evidence, coverage availability, flag, rule+version)
 |
[D3] Decision table v0.3 -> findings with owners -> at most one customer item
 |    --~ decided / ready for decision / all verified: "No request needed"
 |    --~ unreadable coverage / unclassified evidence / unexpected status /
 |        applicability unknown: "Manual review"
 |    --~ internal steps only (evidence review, checksum, coverage not migrated)
 |    --~ selected rule or wording not approved: "Possible gap - rule pending approval"
 |    each of these: panel shows rule results, no button, no run, 0 model calls
 |    (a raised intake flag was already recorded at D2)
 |
[H] Approved customer item selected -> adjuster presses "Find next request" (POST)
 |
[D4] Start the run (one BEGIN IMMEDIATE transaction)
 |    actor boundary again + form token -> recompute D2/D3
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
 |    V1 shape -> V2 item = selected rule, rule and catalog approved
 |    -> V3 approved opening, 0-2 different approved closings
 |    --~ any check fails: no AI draft, failed check named (no repair call)
 |    render: opening + description of the SELECTED RULE + closings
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
    B -->|Claim decided or nothing missing| C[No request needed]
    B -->|Only internal checks remain| D[Internal step shown, with who acts]
    B -->|Records unclear or rule not approved| E[Manual review or pending approval]
    B -->|One missing customer item| F[Adjuster asks for a draft. The system checks access and reads the claim with two read-only tools]
    F -->|Access is not allowed| S[Stopped. Nothing drafted. The attempt is recorded]
    F --> M[The AI picks from approved phrases - one call]
    M -->|The AI unexpectedly asks for a tool| S
    M --> G[Automatic checks, then the system writes the note from approved wording]
    G -->|Fails a check| H[No AI draft - the recorded facts are shown]
    G -->|Passes| I[Adjuster approves or rejects with a reason]
    I --> J[Nothing is sent. Claim status does not change. Every step is recorded.]
```
