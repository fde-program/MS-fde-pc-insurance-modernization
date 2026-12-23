# NR-07 Two read-only tools run and checked by the server

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-2.5h |
| Depends on | NR-03, NR-04, NR-05, NR-06 |
| Blocks | NR-08 |
| Status | Approved; not started |
| Client approval | Approved 2026-12-22 on the program platform (claims manager); the later clarification is listed [separately](README.md#week-3-clarifications-after-the-reviewed-version) |

Requirements: W3-CR5, W3-CR7, W3-CR8, W3-CR9, W3-CR13, W3-CR14, W3-CR23, W3-CR24. Design: [architecture sections 3 and 4](../week-03/architecture.md#3-tools-and-results), [security section 4](../week-03/security-privacy.md#4-business-audit-records-and-technical-logs).

## Who it helps and what changes

- **Security engineer:** both tools use the adjuster's own permissions, and the server checks them before each tool runs; a refusal stops the run with nothing drafted.
- **AI platform administrator:** every tool execution, allowed or denied, has an audit record with all the agreed fields.
- **Client technical lead:** exactly two read-only tools, bound to the claim by the server. Running them from the application is confirmed to meet the request; both are required, and one run ID links them to the draft.

## Scope

In: `get_claim_snapshot` and `list_claim_evidence` as read-only projections built on the NR-04 canonical facts; one function that authorizes, runs and audits a tool; tool-call and security-stop audit records. Testable without a model.

Out: the model call (NR-08); any write tool; any way for the model or a form to choose a tool or a claim; changes to `TOOL_SPECS` or the System page.

## Acceptance criteria

1. Both tools return only the fields in [architecture section 3](../week-03/architecture.md#3-tools-and-results); evidence is capped at 20 items with `count` and `truncated`; an empty list is a valid `ok` result.
2. On a flagged claim, `line_of_business` is omitted and `intake_details` is `withheld`.
3. Before each tool runs, the NR-03 boundary re-reads the actor's permission and claim assignment from the database. The claim comes from the run. Both tools run as the adjuster who started the run; there is no service, system or elevated identity.
4. A refused check blocks the tool before it runs and ends the run as a security stop: `next_request.tool_call` (denied, with reason) and `next_request.security_stop` are recorded, and the result tells the caller to stop.
5. Access removed after the first tool blocks the second.
6. If the first tool is refused or fails, the second is not run.
7. A database error gives `tool_failed`; an audit write failure gives `audit_failed`; neither is retried.
8. Every tool execution writes `next_request.tool_call` with run ID, tool, timestamp, authorization result and reason, execution status, latency and actor ID; no claim free text or excluded identifiers. Both records of a run carry the same run ID and the adjuster's actor ID, and are readable only through the business audit (`view_system`) and, as the run trace, by the assigned adjuster (NR-09).
9. Tool results never contain claim text, names, amounts, `JVM-*`, `AS400-*` or policy numbers, including when evidence titles and bodies hold instruction-like text.
10. Neither tool writes to the database; a test compares the claim and evidence rows before and after.

## Failure scenarios

Permission removed; claim reassigned before the first tool and between the two; database error; audit failure; no evidence; more than 20 evidence records.

## Testing

Unit tests of the function for each scenario above; projection tests on seeded and synthetic claims, including injection text; audit-field tests. No model needed.

## Integration notes from the NR-06 review

They detail criteria that are unchanged.

- **Withholding:** NR-06 only supplies the signal, `IntakeFlag.withhold_details`. The projection must act on it: leave out `line_of_business` and return `intake_details: withheld`. Take the flag from the server's own records for the run's claim, never from a caller's free value.
- **Both tools** check the adjuster who started the run again, each for itself, and record the same run ID.

## Technical references

[contracts.py](../../app/modernization/contracts.py) (`ToolSpec`), [local_baseline.py](../../app/modernization/local_baseline.py) (`TOOL_SPECS`), `record_audit()` in [app/services/common.py](../../app/services/common.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
