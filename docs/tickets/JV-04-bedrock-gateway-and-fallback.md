# JV-04 Bedrock gateway with safe fallback

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-3h |
| Depends on | Client approval. Can run in parallel with JV-03 |
| Status | Done (merged to `dev`) |
| Client approval | Approved 2026-12-10 (email) |

## User story

As a supervisor, I want AI answers when the model service is available, and an unmistakable fallback when it is not, so that the desk never stops.

## Acceptance criteria

1. `BedrockGateway` implements the existing `ModelGateway.complete()` contract through the Amazon Bedrock Runtime Converse API. No parallel interface is created.
   - The model ID and region come from `LOSS_DESK_BEDROCK_MODEL_ID` and `AWS_REGION`.
   - Credentials come only from the standard AWS environment chain. This supports either a Bedrock API key or temporary AWS credentials.
   - Nothing secret is stored in `Settings`, code, logs or the repository.
2. `LOSS_DESK_MODEL_PROVIDER` defaults to `none`. With `none`, no AWS client is ever created; a test makes client creation fail if it is attempted.
3. Limits: a connect timeout of at most 5 seconds, a read timeout of at most 20 seconds, and one attempt. Each failure below maps to a named fallback reason and never raises an error to the page:
   - missing credentials;
   - connection failure;
   - timeout;
   - throttling;
   - access denied;
   - a malformed response.
4. On success, `ModelResult` reports the provider, the model, input and output token counts taken from the response, and `fallback_used=False`.
5. `.env.example` lists the variable names with no values. `docs/operations.md` explains how to set them in a PowerShell session.
6. `boto3` is added to the dependencies and `uv.lock` is regenerated. `uv sync --locked --group dev` succeeds, and the full suite passes with every `AWS_*` variable unset, using a stubbed client.
7. No test makes a live call.

## Technical references

- Contract: [app/modernization/contracts.py](../../app/modernization/contracts.py).
- Configuration pattern: `Settings.from_env()` in [app/config.py](../../app/config.py). Add non-secret fields only.
- Wiring: `create_app()` in [app/main.py](../../app/main.py).
- New files: `app/modernization/bedrock.py`, `.env.example`, `tests/test_bedrock_gateway.py`.
- Changed files: [pyproject.toml](../../pyproject.toml), `uv.lock`, [docs/operations.md](../operations.md).
- Secrets: `.env` is git-ignored and cannot be read by the coding assistant. A pre-commit secret scan runs on every commit.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, a clean install from the lockfile is confirmed.
