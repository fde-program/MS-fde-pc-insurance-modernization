# Week 3 evaluation results

Results for the next-request assistant, recorded **only** as measured ([evaluation plan](evaluation-plan.md)). Anything not listed here has not been run. The full report is part of [NR-10](../tickets/NR-10-evaluation-live-check-and-demo.md).

## 1. NR-02 live gateway check

**Status: passed on 2026-12-22 at the third attempt, after two failures. [NR-02](../tickets/NR-02-structured-model-call.md) criterion 5 is met. AI drafting stays off: NR-08 is not built, and lines A, B1 and B2 have business agreement but are not switched on ([approval record](../tickets/README.md#week-3-approval-record)).**

Run by the delivery engineer with `scripts/next_request_live_check.py --live`: one call per attempt, the same synthetic item and phrases each time, no claim data. Model `us.amazon.nova-lite-v1:0`, region `us-east-1`, through the FDE gateway.

| Point | Attempt 1 (21:16:49 UTC) | Attempt 2, the permitted rerun (21:17:48 UTC) | Attempt 3 (21:36:47 UTC) |
|---|---|---|---|
| Prompt | `next-request-live-check-v1` | `next-request-live-check-v1` | `next-request-live-check-v2` |
| Code | Commit `378f082` | Commit `378f082` | `378f082` plus the v2 prompt change, not yet committed at the time |
| Endpoint verified as the gateway | Pass | Pass | Pass |
| Call succeeded | Pass | Pass | Pass |
| Answer is raw JSON with exactly the three keys | **Fail**: the reply was wrapped in a Markdown code fence | **Fail**: same | Pass, no code fence |
| IDs valid | **Fail**: not checked, because the answer was not raw JSON | **Fail**: same | Pass |
| Usage reported | Pass | Pass | Pass |
| Finished within 25 s | Pass | Pass | Pass |
| Latency | 2431 ms | 1843 ms | 2283 ms |
| Tokens in / out | 151 / 42 | 151 / 42 | 214 / 29 |
| Estimated cost | Not estimated (prices not set) | Not estimated (prices not set) | Not estimated (prices not set) |

The check does not store replies, so whether the content inside the fences of attempts 1 and 2 was otherwise correct is not known.

### Handling of the two failures (criterion 6)

- Both results were recorded here and AI drafting stayed off.
- The delivery engineer told the AI platform administrator, who confirmed that strict validation must be kept.
- Validation was not relaxed: a fenced answer still fails.

### Prompt v1 and v2

| | v1 | v2 |
|---|---|---|
| Format instruction | One short "no code fence" instruction | States the first and last character, asks for plain text and not Markdown |
| Example | None | One raw JSON example, with IDs that are not valid for the check |
| Live result | 0 of 2 passed, both fenced | 1 of 1 passed, not fenced |

Only the prompt changed between the attempts; validation, gateway, model settings and architecture did not. The result is consistent with the v2 wording fixing the fence, but does not show which part of it helped.

**One passing call is not evidence of reliability.** It shows that the structured call can work end to end through the gateway. It gives no pass rate, says nothing about other inputs, and supports no claim about the 95-in-100 target, latency or cost. Those need the live evaluation in [NR-10](../tickets/NR-10-evaluation-live-check-and-demo.md), which also needs NR-03 to NR-09. NR-08 has its own prompt, which needs its own evidence.
