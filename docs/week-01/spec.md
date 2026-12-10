# Week 1 spec: Claim Brief proof of concept

Juniper Vale Mutual Loss Desk. Version 2 of the spec, dated 2026-12-09. Status: **tickets JV-01 to JV-05 approved by the client on 2026-12-10; JV-06 revised and awaiting re-approval** (see [the approval tracker](../tickets/README.md#client-approval)). Every record in this repository is synthetic.

## 1. Problem

Supervisors read every evidence note on every open claim before they hand out work, and a wind event roughly doubles that morning queue. The client wants three things from Week 1:

- a quick, low-risk demonstration that AI can help with that reading;
- an honest assessment of the inherited system;
- a plan for what comes next.

The desk must keep working whether or not the AI part is available.

## 2. Requirements ledger

Client sources are paraphrased. The original correspondence is not stored in this repository.

### Confirmed requirements (stated by the client)

| ID | Requirement | Source |
|---|---|---|
| CR1 | Reduce the supervisors' reading load without getting in the desk's way | Client brief and correspondence |
| CR2 | A quick proof of concept: give it a claim and its policy, ask a few questions, show the answers. It does not need to be perfect | Client brief and correspondence |
| CR3 | An honest assessment of the inherited system | Client brief and correspondence |
| CR4 | Nothing may lean toward a claim decision. State uncertainty and leave the decision to the adjuster | Risk partner note; correspondence |
| CR5 | Never fabricate the dwelling limit on JVM-CL-250902, and tell adjusters plainly that it is missing | Records manager note; correspondence |
| CR6 | `AS400-*` case references must not leave the server. Policyholder details and case references stay inside Juniper Vale | Records manager note; correspondence |
| CR7 | With no key or no connection, recorded information stays visible, under a notice nobody could mistake for an AI answer | Correspondence |
| CR8 | The client judges the result on supervisor reading time and wants to know who timed each claim and how | Correspondence |
| CR9 | Model credentials live only in environment variables, never in the repository, logs or chat. Tests run without them | Client brief |

### Assumptions to confirm

| ID | Assumption |
|---|---|
| A1 | "Supervisor" means any signed-in role with `view_claim`. The app has no supervisor role, and no new role is added |
| A2 | "Its policy" means the coverage limits and deductibles frozen on the claim at first notice. Policy wording and exclusions are out of Week 1, because exclusion text pushes answers toward a coverage decision |
| A3 | Claim, policy and evidence numbers count as case references, so none is sent to the model. Evidence is sent as aliases (E1, E2 and so on) and mapped back on the server |
| A4 | The no-leave rule for `AS400-*` references applies to the new AI and logging paths. The existing FNOL v1 acknowledgement and payment-instruction contracts are unchanged (ADR 0004, ADR 0005) |
| A5 | Three preset questions satisfy "ask it a few questions". Week 1 has no free-text question box |
| A6 | Live AI calls may run on synthetic seed data through the Amazon Bedrock access provided for this engagement |

### Superseded items

- The earlier 30% reading-time target is withdrawn because the client did not confirm a number. Week 1 reports measured times and the measurement method instead.
- Live Bedrock is **not** a blocking deliverable. A live check runs only after the offline privacy and safety tests pass.

## 3. Proposed solution

A read-only **Claim Brief** on the existing claim detail page, in two parts:

1. **Recorded facts**: always shown, deterministic, no model involved.
   - Every evidence record with its link, title, category, review status, source and checksum state, plus an "N of M verified" count.
   - Attention flags derived only from system data: no evidence recorded; fewer than two verified records; records awaiting review or rejected; coverage not migrated; checksum awaiting backfill; the current policy no longer matching the coverage frozen at first notice.
   - The coverage frozen at first notice, read through `coverage_view()`. Live policy amounts are never shown.
2. **AI answers**: generated only when a supervisor presses a button. The three preset questions are:
   - What evidence is on file, and what does it say?
   - What is missing, unverified or conflicting?
   - What coverage was recorded when the claim was opened?

   Every statement must cite the evidence it relies on. The answer is checked before it is shown, and withheld if it fails a check.

The model receives only an allow-listed, scrubbed set of fields. It has no tools and no write access. Claim decisions stay with adjusters (ADR 0002).

### Telling AI answers from recorded facts at a glance

| State | What the supervisor sees |
|---|---|
| AI answers | A separate bordered panel with a text badge "AI-generated draft: check cited evidence", plus the model, prompt version and time. Each statement links to its evidence |
| Fallback | A grey notice with no AI badge: "AI summary unavailable. Showing recorded information only. No AI summary was generated. AI-based conflict checking was not performed." It ends with a short reason (not configured, connection failed, timed out) |
| Withheld | A grey notice with no AI badge: "AI summary withheld: the response did not pass safety checks. Showing recorded information only." |

The recorded-facts section is identical in all three states. Labels are text, never colour alone.

### Screen sketch

```
+-- JVM-CL-250902 ------------------------------------- Denied --+
| CLAIM BRIEF - Recorded facts (from Loss Desk records)          |
|  Evidence: 1 of 1 verified - JVM-EV-250163 Statement, Verified |
|  Needs attention: fewer than 2 verified; checksum pending      |
|  Coverage frozen at first notice:                              |
|    Dwelling ......... Not migrated (no amount on record)       |
|    Deductible ....... Not migrated (no amount on record)       |
|  +-- [AI] AI-generated draft: check cited evidence ----------+ |
|  | model - prompt v1 - 10:42                                  | |
|  | ...answers, each with [JVM-EV-250163] links...             | |
|  +------------------------------------------------------------+ |
|  -- or, when AI is unavailable --                              |
|  | AI summary unavailable. Showing recorded information only. | |
|  | No AI summary was generated. AI-based conflict checking    | |
|  | was not performed.                                         | |
+----------------------------------------------------------------+
```

## 4. Scope

**In scope**
- The recorded-facts brief on every claim.
- Model input allow-list, scrubbing and evidence aliases.
- The output guard.
- An Amazon Bedrock gateway that implements the existing `ModelGateway` contract.
- The three display states: AI answers, fallback and withheld.
- Metadata-only logging.
- Offline tests.
- A gated live check on the five seeded claims plus a conflict case.
- The reading-time measurement.
- Doc updates where behaviour claims change, plus a new ADR 0006.

**Out of scope**
- Free-text questions.
- Policy wording, exclusions and coverage determinations.
- Any recommendation to approve, deny or pay.
- Saving or caching AI output.
- Retrieval or embeddings.
- New roles or authentication changes.
- Any database write from the brief.
- Fixing the inherited defects listed in the [assessment](assessment.md).
- A supervisor queue view.
- Changes to the FNOL v1 or payment-instruction contracts.
- Edits to the files whose hashes the handoff test pins.
- Deployment.

**If time runs short:** keep the facts panel, the fallback and the safety tests. Cut polish first, then the live-check script. AI answers never ship without the output guard.

## 5. Expected brief on the seeded claims

| Claim | Frozen coverage | Evidence | Flags |
|---|---|---|---|
| JVM-CL-250871 (Approved, pre-migration) | Dwelling $338,000; Other structures $33,800; All perils deductible $1,500 | 2 of 2 verified | Checksum awaiting backfill (JVM-EV-250119); policy no longer active (expired) |
| JVM-CL-250902 (Denied, pre-migration) | Dwelling **Not migrated**; All perils deductible **Not migrated**; no amount anywhere | 1 of 1 verified | Fewer than 2 verified; dwelling and deductible not migrated; checksum awaiting backfill (JVM-EV-250163); current policy differs |
| JVM-CL-260014 (Under review) | Dwelling $420,000; Other structures $42,000; All perils deductible $2,500 | 2 of 2 verified | None |
| JVM-CL-260015 (Evidence required) | Personal auto liability $300,000; Collision deductible $1,000 | 0 of 1 verified | Fewer than 2 verified; JVM-EV-260043 awaiting review |
| JVM-CL-260016 (Submitted) | Dwelling $365,000; Other structures $36,500; All perils deductible $1,500 | None recorded | No evidence; fewer than 2 verified |

After the Polaris extract 0043 is applied:
- JVM-CL-260014 still shows $420,000 frozen, never the live $435,000, and is flagged as differing.
- JVM-CL-260016 is flagged because its policy was cancelled.

## 6. Risks

| Risk | Mitigation |
|---|---|
| The model invents a figure or leans toward a decision | Output guard withholds the whole answer; facts stay deterministic |
| Policyholder details or case references reach the model or logs | Allow-list, scrubbing, aliases and metadata-only logs, each with tests |
| Evidence text carries prompt-injection | Evidence is passed as data, the model has no tools, and the output guard still applies |
| The model service is unavailable or the key expires | Fallback state; live results recorded on Friday in case the key is gone by Monday |
| Seeded claims hold only 0 to 2 short notes, so reading-time savings will be small and noisy | Report raw measurements and limitations; propose a realistic synthetic surge set for Week 2 |
| Client approval arrives late | Recorded-facts brief first; it can be demonstrated on its own |

## 7. Open questions

Items 1 to 6 are for the client; item 7 is for the delivery team.

1. Approval of this scope, the tickets and assumptions A1 to A6.
2. Is the AI-versus-fallback presentation above clear enough?
3. Is the reading-time method in [evaluation.md](evaluation.md) acceptable?
4. Where should the inherited `AS400-*` references that already leave the server go (assessment F8)?
5. Who owns the inherited defect backlog?
6. Are policy wording and exclusions wanted in a later week?
7. Will valid model access be available for the Monday demo?

Related: [assessment](assessment.md), [evaluation](evaluation.md), [tickets](../tickets/README.md).
