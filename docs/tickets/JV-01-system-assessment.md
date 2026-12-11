# JV-01 Inherited system assessment

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2h |
| Depends on | None. This is documentation and may proceed before client approval |
| Status | Done (merged to `dev`) |
| Client approval | Approved 2026-12-10 (email) |

## User story

As the claims operations lead, I want an evidence-backed read of the inherited Loss Desk, so that I know what to trust and what to fix before relying on AI.

## Acceptance criteria

1. [docs/week-01/assessment.md](../week-01/assessment.md) gives the following for every finding:
   - an ID;
   - a category (data, business rule, security or engineering);
   - its evidence, as a file and line or a fixture;
   - the business impact;
   - the severity;
   - a recommended next step;
   - a status (verified or to verify).
2. It states plainly that the migrated data is not clean. It backs this with at least three verified examples:
   - the unmigrated limit and deductible on JVM-CL-250902;
   - the `AS400-000000` sentinel reference;
   - the paused checksum backfill.
3. It separates inherited defects, which Week 1 does not fix, from the Week 1 changes.
4. It quotes no client email and contains no credentials or real data.
5. `uv run python -m scripts.check_docs` passes.

## Technical references

- Data: [app/seed.py](../../app/seed.py), [app/legacy/coverage.py](../../app/legacy/coverage.py), [fixtures/polaris/](../../fixtures/polaris/extract_0043.psv)
- Rules: [app/services/claims.py](../../app/services/claims.py), [app/routes/web.py](../../app/routes/web.py)
- Security: [app/auth.py](../../app/auth.py), [app/config.py](../../app/config.py), [docs/roles-and-security.md](../roles-and-security.md)
- Contracts: [ADR 0004](../adr/0004-fnol-v1-compatibility.md), [ADR 0005](../adr/0005-transactional-payment-outbox.md)

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the findings are reviewed against the cited sources.
