# NR-07 Two read-only tools run and checked by the server

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-2.5h |
| Depends on | NR-03, NR-04, NR-05, NR-06 |
| Blocks | NR-08 |
| Status | Built, not merged; independent review passed |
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

## Implementation notes

- **One transaction per tool** (`BEGIN IMMEDIATE`) holds the access check, the read and the audit record. Any wait to start it comes before the check, and access, the intake flag and the claim cannot change until the record is saved. The tools only read; the audit record is the one write.
- **Results only after both commits.** If a tool, its audit record or its commit fails, `run_tools()` returns a failure code and no result, also not the first tool's.
- **The run is checked too.** The run ID, claim, claim number and adjuster must match an active stored run. If not, `RunRefused` is raised and nothing is recorded.
- **Least data.** The queries read only the columns they need, not `Repositories.get_claim()`, which also loads names and evidence text. They use the NR-04 types and statuses, and a test compares the results with `assess()`. On a flagged claim the policy is not read at all.
- **Values that are not listed:** an unknown evidence type is returned as `other`. An unknown claim or evidence status is `tool_failed`, because it could be any text.
- **Access that cannot be read** (criterion 7) blocks the tool with `tool_failed`. The record says `denied`, reason `check_failed`; it is not a security stop, because no refusal was established.
- **No record is possible** when the transaction cannot start: the tool did not run, the result is `tool_failed`, and the technical log has the run ID.
- **Withholding only ever tightens** (criterion 2). Both tools check the flag stored at run start and the current one, each in its own transaction. If the stored flag was raised, the details stay withheld even when a later reading is clear, because the run's audit record already says "withheld". If the flag is raised between the tools, the released snapshot is reduced to the withheld form. A stored state other than `clear` or `not_applicable` withholds too.
- **Lock waits:** SQLite's busy timeout is 2 s for each wait. Each tool can wait to start and to commit, so the nominal budget for both is 8 s. It is not a strict limit: 8.42 s was measured in review for four waits, and 2.75 s for one. NR-08 checks the deadline after the tools.
- **Ending the run:** NR-07 records the security stop and tells the caller to stop. NR-08 closes the run row with `finish_run()`.

## Integration notes from the NR-06 review

They detail criteria that are unchanged.

- **Withholding:** NR-06 only supplies the signal, `IntakeFlag.withhold_details`. The projection must act on it: leave out `line_of_business` and return `intake_details: withheld`. Take the flag from the server's own records for the run's claim, never from a caller's free value.
- **Both tools** check the adjuster who started the run again, each for itself, and record the same run ID.

## Technical references

[contracts.py](../../app/modernization/contracts.py) (`ToolSpec`), [local_baseline.py](../../app/modernization/local_baseline.py) (`TOOL_SPECS`), `record_audit()` in [app/services/common.py](../../app/services/common.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
