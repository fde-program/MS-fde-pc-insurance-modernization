# NR-01 Week 3 documentation: spec, decision table, ADR and diagrams

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 1-2h after approval (drafting done 2026-12-22) |
| Depends on | None |
| Blocks | Every other NR ticket (approval) |
| Status | Approved; documents drafted (version 4), rule decisions still to be recorded (criterion 7) |
| Client approval | Approved 2026-12-22 on the program platform (claims manager). The business rules and wording are still pending |

Requirements: W3-CR1 to W3-CR24 ([spec](../week-03/spec.md#2-requirements-ledger)).

## Who it helps and what changes

- **Claims manager:** one place to approve or correct the business rules, their wording and the tickets, rule by rule.
- **Security engineer, AI platform administrator, client technical lead:** their requirements, our proposals and what is still open are written down separately, with readers, storage and retention per data type, and the identity limitation stated.
- **Program reviewers:** the design and its two diagrams can be reviewed before any code.

## Scope

In: [spec](../week-03/spec.md), [user stories](../week-03/user-stories.md), [decision table](../week-03/decision-table.md), [architecture](../week-03/architecture.md), [workflow diagrams](../week-03/workflow.md), [security, privacy and retention](../week-03/security-privacy.md), [evaluation plan and demo](../week-03/evaluation-plan.md), [ADR 0008](../adr/0008-next-request-assistant.md), tickets NR-01 to NR-10 and the Week 3 section of the [ticket index](README.md#week-3-tickets).

Out: any code; any change to Week 1 or Week 2 tickets or documents.

## Acceptance criteria

1. The spec separates confirmed requirements, engineering decisions, working assumptions and pending decisions, each with a source or owner.
2. The decision table gives each customer item its applicability, satisfaction, owner, missing and replacement conditions, priority, approved wording and approval status; lists every rule with its source; gives examples on existing claims; and names the minimum approvals for an end-to-end demo.
3. The six outcome classes are defined: missing customer evidence, evidence awaiting internal verification, rejected evidence needing replacement, missing or unavailable coverage information, no request needed, and insufficient information.
4. The technical diagram shows deterministic, AI and human steps, authorization, tool execution, the single model call, validation, memory lifecycle, retries and limits, audit events, approval and rejection, and failure paths. The business diagram fits one slide.
5. Readers, storage location, minimization and a proposed retention period are stated for drafts, rejection reasons, traces, run metadata, the cost ledger, audit records and logs, marked as working assumptions; audit rows stay append-only.
6. The local role picker is documented as not authentication, and W3-CR22 as not met, with the decision requested.
7. After approval: the claims manager's decision per ticket and per rule is recorded in the [approval record](README.md#week-3-approval-record), and the documents are corrected to match.
8. The spec states what the fixed workflow gives up compared with an agent loop, and records each stakeholder's position on it without claiming an approval.
9. `uv run python -m scripts.check_docs` passes; documents are ASCII.

## Failure scenarios

- A rule or wording is corrected or rejected: the decision table version rises and the affected tickets are updated before implementation.
- Approval does not arrive: no implementation starts; the schedule risk is raised with the claims operations director.

## Testing

Documentation check; review of consistency across the spec, tickets and ADR.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
