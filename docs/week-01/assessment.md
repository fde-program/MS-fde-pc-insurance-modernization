# Inherited system assessment

Juniper Vale Mutual Loss Desk, assessed on 2026-12-09 against commit `b5e26cc`. Delivered under ticket [JV-01](../tickets/JV-01-system-assessment.md). Every record in this repository is synthetic.

## Verdict

**The migrated data is not clean.** The January 2026 Polaris migration left the gaps listed below, and the code that consumes them has known blind spots. The application itself is in good shape:

- the claim journey works end to end;
- authorization is enforced on the server;
- the inherited contracts are tested;
- all four repository checks passed at the baseline (41 tests).

None of the findings below is fixed in Week 1. Week 1 adds a read-only Claim Brief ([spec](spec.md)) that works around F1, F3 and F10 and shows them openly. The rest form a backlog for the client to prioritise.

Severity:
- **High** means it can produce a wrong payment, a wrong reference, or unauthorised access if the app leaves the laptop.
- **Medium** means it weakens audit or reproducibility.
- **Low** means hygiene.

## What works and can be reused

- **Frozen coverage.** Coverage is frozen onto each claim at first notice. `coverage_view()` in `app/legacy/coverage.py` reads both snapshot generations.
- **Server-side checks.** Authorization (`app/auth.py`), actor-bound CSRF tokens, CSP headers and autoescaping are enforced on the server, and tests call forbidden endpoints directly.
- **Append-only records.** Evidence, claim events and the audit log are append-only. Decisions are recorded only by the adjuster role (ADR 0002).
- **Inherited integrations.** The Polaris mirror import, the FNOL v1 bridge and the payment outbox follow ADRs 0003 to 0005 and have tests.
- **A ready model contract.** The modernization contract (`ModelGateway`, `ModelRequest`, `ModelResult` in `app/modernization/contracts.py`) already has fields for citations, fallback and cost.

## Findings

### Data and migration

| ID | Finding | Evidence | Impact | Severity | Next step | Status |
|---|---|---|---|---|---|---|
| F1 | JVM-CL-250902 has an unmigrated dwelling limit (`lim: 0`) **and** an unmigrated deductible (`dedAmt: 0`). Both amounts are unknown on the claim. The current policy record shows $365,000, which must never be used as a substitute | `app/seed.py:114`; `app/legacy/coverage.py:77,85`; `fixtures/polaris/extract_0042.psv` | A summary or a person reading the live policy would quote a fabricated limit | High | The Claim Brief says "Not migrated" plainly; recover the amount from the archived Polaris record | Verified |
| F2 | JVM-CL-250902 carries the sentinel case reference `AS400-000000` (unknown pre-migration reference) | `app/seed.py:113` | Downstream reconciliation cannot match this claim | Medium | Records team to supply the true reference | Verified |
| F3 | The evidence checksum backfill is paused. JVM-EV-250119 and JVM-EV-250163 have no SHA-256 | `app/seed.py:444-463`; `tests/test_legacy_data.py:41-51` | The integrity of two migrated documents cannot be proven | Medium | Resume the backfill once DMS export access returns | Verified |
| F4 | Migrated claims lost their intermediate status history | `app/seed.py:383-385` | The timeline cannot show how a migrated claim reached its decision | Low | Record as a known limitation | Verified |
| F5 | JVM-CL-250902 was decided with 1 verified evidence record, but the current rule requires 2 before decision review | `app/seed.py:203-217`; `app/services/claims.py:153-154` | The recorded decision cannot be reproduced under today's rules | Medium | Records or claims lead to confirm whether more evidence exists in the archive | Verified |
| F10 | Migrated evidence text starts with a source-system tag, `[AS400 DMS migration 2026-01-15]` | `app/seed.py:178,193,208` | Leaks legacy-system detail into any text consumer | Low | Scrubbed before any model call in Week 1 | Verified |

### Business rules

| ID | Finding | Evidence | Impact | Severity | Next step | Status |
|---|---|---|---|---|---|---|
| F6 | The settlement limit check compares against the **largest** coverage line, not the coverage that applies. When any line is unmigrated, **any** amount passes as `legacy-snapshot-unverified` (audited, not blocked) | `app/services/claims.py:263-279`; `app/legacy/coverage.py:56-62` | An over-limit approval can be recorded and queued for payment | High | Claims lead to define the applicable-coverage rule; block or route unverified approvals | Verified |
| F7 | New claims get an invented `AS400-*` reference: `884000 + last 3 digits of the claim number`. It repeats every 1,000 claims and does not match the seeded pattern | `app/services/claims.py:89`; `app/seed.py:133,149,165` | Two claims can share a reference that reconciliation trusts | High | Decide whether post-migration claims need an AS400 reference at all | Verified |
| F8 | `AS400-*` references already leave the server: as `caseRef` in the FNOL v1 acknowledgement and as `legacyCaseRef` in payment instructions. This conflicts with the records team's rule that they stay on the server | `app/legacy/fnol_v1.py:107,166`; `app/services/outbox.py:45` | The policy and the contracts disagree | Clarify | Client to confirm the rule's scope; Week 1 changes neither contract (ADR 0004, 0005) | Verified |
| F9 | The "mirror moved" banner compares raw JSON, so a generation-1 snapshot never equals a generation-2 policy even when the amounts match. No seeded claim shows the false alarm today | `app/routes/web.py:176-179` | Future false divergence warnings | Low | Compare through `coverage_view()` (the Claim Brief already does) | Verified |
| F11 | The settlement amount is truncated to whole cents with no warning (`int(Decimal * 100)`) | `app/services/claims.py:17` | Silent rounding of fractional input | Low | Reject inputs with more than 2 decimals | Verified |

### Security

These are acceptable for the documented loopback-only setup, but each blocks any shared or hosted use.

| ID | Finding | Evidence | Impact | Severity | Next step | Status |
|---|---|---|---|---|---|---|
| S1 | The role picker is unauthenticated, and the cookie holds the raw actor ID. Anyone can act as the adjuster | `app/routes/web.py:44-58`; `app/auth.py:29-33` | Full decision authority for anyone who can reach the app | High if deployed | Real identity provider before any deployment | Verified |
| S2 | `POST /session` has no CSRF check | `app/routes/web.py:44` | Another site can switch the user's role | Medium | Add a CSRF check or replace with real login | Verified |
| S3 | The session secret and bridge key have hard-coded defaults. CSRF tokens are a static HMAC per actor and never expire | `app/config.py:13,16`; `app/auth.py:13-14` | Tokens can be forged by anyone who knows the default secret | High if deployed | Refuse to start outside `local` without real secrets; rotate tokens | Verified |
| S4 | The claim JSON API returns holder name, address, `AS400-*` reference and live coverage to every role | `app/routes/api.py:27-33`; `app/repositories.py:116-155` | Wider data exposure than each role needs | Medium | Shape responses per role | Verified |
| S5 | `notice` and `error` query values are shown on the page (escaped). A crafted link can display a fake "decision recorded" message | `app/routes/web.py:27-32`; `app/routes/context.py:23-24` | Social engineering | Low | Use server-side flash messages | Verified |
| S6 | Evidence text is untrusted. Once sent to a model it becomes a prompt-injection channel | `docs/roles-and-security.md` (untrusted content) | A note could try to steer the AI answer | Medium (new) | Week 1: data-only prompt, no tools, output guard | Verified |
| S7 | The application has no logging, so model usage cannot be audited | `app/` has no logging calls | No trail for AI requests | Medium (new) | Week 1: metadata-only log per AI request | Verified |

### Engineering

| ID | Finding | Evidence | Impact | Severity | Next step | Status |
|---|---|---|---|---|---|---|
| E1 | `with connect(...)` commits but never closes SQLite connections | `app/db.py:152-157` | Connection handles leak in long runs | Low | Close connections explicitly | Verified |
| E2 | Nobody owns two inherited failure paths: quarantined Polaris rows and drifted FNOL second calls (JVM-404) | ADR 0003; ADR 0004; `docs/operations.md` | Problems are recorded but never worked | Medium | Client to assign an owner and a review state | Verified |
| E3 | `scripts/check_docs.py` reads docs with the machine's default encoding. On a machine whose locale is cp1251, a curly quote in any doc makes the check fail, while it passes elsewhere | `scripts/check_docs.py:35` | Docs checks can fail or pass depending on the machine | Low | Read with `encoding="utf-8"` | Verified on this workstation |
| E4 | `tests/test_handoff.py` pins the SHA-256 of ADRs 0001 to 0005, four test files, and `handoff/example-engineering-evidence.json`. Line-ending conversion or any edit breaks the suite | `handoff/payments-insurance-evidence.json`; `tests/test_handoff.py:44-47` | Easy to break the handoff unknowingly | Info | Never edit those files; keep `core.autocrlf=input` | Verified |
| E5 | GitHub reports a moderate Dependabot alert on the default branch. Dependabot's branch bumps the test runner pytest from 8.4.2 to 9.0.3: it widens the range in `pyproject.toml` from `<9` to `<10` and rewrites `uv.lock` in format revision 5 (currently 3). Advisory details not reviewed: the alert page needs a signed-in session | branch `dependabot/uv/pytest-9.0.3`; `pyproject.toml` (dev group) | Test tooling only; the running app does not use pytest. A major version and a newer lockfile format could break `uv run pytest` or `uv sync --locked` | Medium (pending advisory review) | After Week 1: apply on a branch from `dev`, run the four checks and `uv sync --locked`, then merge via `dev`; do not merge straight into `main` | To verify |

## Week 1 changes versus inherited defects

The Claim Brief changes no existing rule, contract or record:

- it shows F1, F3 and F5 as flags;
- it scrubs F10 before any model call;
- it adds safeguards for S6 and S7.

Every other finding above stays as it is until the client prioritises it.

Related: [spec](spec.md), [evaluation](evaluation.md), [tickets](../tickets/README.md).
