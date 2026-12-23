# NR-02 One structured model call through the gateway

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 1-2h, plus a manual live check (about 15 min) |
| Depends on | NR-01 approval |
| Blocks | NR-08 |
| Status | Merged to `dev` (PR #28). **Criterion 5 passed** on 2026-12-22 at the third live attempt, with prompt v2, after two failures handled under criterion 6 ([results](../week-03/evaluation.md#1-nr-02-live-gateway-check)). AI drafting stays off until NR-08 and the business approvals |
| Client approval | Approved 2026-12-22 on the program platform (claims manager) |

Requirements: W3-CR5, W3-CR8, W3-CR12, W3-CR17. Design: [architecture section 5](../week-03/architecture.md#5-model-call-limits-retries-and-accounting), [ADR 0008](../adr/0008-next-request-assistant.md) decision 3.

## Who it helps and what changes

- **AI platform administrator:** every assistant call goes through the FDE gateway or does not happen, and one short live check shows it working on synthetic data.
- **Engineering:** the assistant reuses the Claim Brief's gateway class, timeouts, failure reasons and cost estimate, with no change to the shared contract.
- **Security engineer:** a tool request hidden beside a valid answer is detected instead of being silently dropped.
- Adjusters see no change from this ticket.

## Scope

In:
- A Week 3 gateway builder in [bedrock.py](../../app/modernization/bedrock.py) that uses `resolve_route(require_gateway=True)` and the existing `BedrockGateway`.
- A Week 3 response check in front of the existing parser: it looks for tool requests before other stop reasons are handled or any text is extracted, and returns the new named reason `unexpected_tool_request`. It applies to Week 3 calls only.
- One set naming the retryable fallback reasons: `throttled`, `service_error`, `connection_failure`.
- A scripted fake gateway in `tests/`, shared with NR-08 and NR-10.
- `scripts/next_request_live_check.py`: dry run by default; `--live` makes one structured call on synthetic data.

Out: changes to `ModelRequest`, `ModelResult`, or the Claim Brief's route and parsing; tools offered to the model; the run and its retry (NR-08).

## Working assumption

Gateway-level structured output enforcement for Nova Lite has not been confirmed. The implementation relies on explicit prompt instructions and strict application-level JSON validation. Invalid responses are rejected.

Source: Theo Lindgren, client technical lead, 2026-12-22, who could not settle this and asked for it to be noted here (W3-WA14 in the [spec](../week-03/spec.md#24-working-assumptions-not-approved)). It is separate from W3-CR17: that covers native tool calling, which this design does not use; this covers the format of the model's answer.

## Acceptance criteria

1. The Week 3 builder refuses to build without the FDE gateway URL (`not_configured`); the Claim Brief's route is unchanged.
2. The request sent to the model contains no tool configuration.
3. Each existing fallback reason is produced by its matching scripted error, and only the three transient reasons are marked retryable.
4. **Tool requests are detected before text is extracted.** If any content block is a tool block (`toolUse` or any other tool type), or the stop reason is `tool_use`, the result is `unexpected_tool_request` with empty output text, whatever else the reply holds: a valid ID answer before or after the block, or a stop reason such as `max_tokens`. Token usage is kept when reported; the tool name, arguments and text are neither returned nor logged. The reason is not retryable.
5. The live check is run by the delivery engineer early after approval, with a synthetic item and phrase catalog. It passes if the endpoint is the gateway, the answer is JSON with exactly `item_id`, `lead_id` and `closing_ids`, the IDs are valid for the synthetic catalog, usage is reported, and the call finishes within 25 s. It records pass or fail per point, latency, tokens and estimated cost, and nothing about any claim.
6. If the check fails after one rerun, the result is recorded, AI drafting stays off (the NR-04 rule panel still works), and the AI platform administrator is told.
7. Existing Claim Brief and gateway tests pass without modification.

## Failure scenarios

Gateway URL or key missing; model access denied; throttling during the check; a tool request alone, beside a valid answer, or with another stop reason; an answer that is not the expected JSON; missing prices (cost recorded as "not estimated").

## Testing

Unit tests for the builder, the request, the tool-request check (raw replies for each case in criterion 4) and the retryable set with the existing stub-client pattern; a test that the Claim Brief gateway still parses as before; no network and no credentials. The manual live check is recorded in the NR-10 report with its date, model and region.

## Technical references

[bedrock.py](../../app/modernization/bedrock.py) (`resolve_route`, `build_brief_gateway`, `BedrockGateway`, `_parse`), [contracts.py](../../app/modernization/contracts.py), [operations.md](../operations.md) (gateway, limits, cost), [ADR 0007](../adr/0007-policy-wording-retrieval.md) decision 7.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. The live check runs only with the delivery engineer's own session credentials; tests never call the network.
