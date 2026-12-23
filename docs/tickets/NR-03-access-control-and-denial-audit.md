# NR-03 Trusted actor boundary, access control and denial audit

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3-4h |
| Depends on | NR-01 approval |
| Blocks | NR-04, NR-07, NR-08, NR-09 |
| Status | Built, not merged; independent review passed |
| Client approval | Approved 2026-12-22 on the program platform (claims manager) |

Requirements: W3-CR2, W3-CR7, W3-CR13, W3-CR15, W3-CR21, W3-CR22. Design: [security section 1](../week-03/security-privacy.md#1-access-control), [section 5](../week-03/security-privacy.md#5-identity-and-the-local-role-picker).

## Who it helps and what changes

- **Security engineer:** only the claim's assigned adjuster can use the assistant on that claim; everyone else is refused on the server, with no claim data and no draft, and the refusal is recorded.
- **AI platform administrator:** one place where the actor is resolved, so the actor ID in every audit record comes from the server session, and the identity limitation is written down rather than hidden.
- **Adjusters:** no visible change except that the assistant appears only on their own claims.

## Scope

In: permission `draft_next_request` for the adjuster role; one trusted actor boundary (resolve actor from the session, check permission, check claim assignment, return a typed result) for later tickets to use on every protected read and write; denial audit records; a second synthetic adjuster and a claim assigned to them **in test fixtures only**; the identity limitation added to [roles-and-security.md](../roles-and-security.md).

Out: a new identity mechanism (the local role picker is used as simulated identity under the proposed prototype exception W3-WA12, pending the AI platform administrator's confirmation; another mechanism would be separately estimated); changes to the seed data or role picker; other routes' permissions; route integration tests (owned by NR-04, NR-08, NR-09, which add their routes).

## Acceptance criteria

1. Only the adjuster role holds `draft_next_request`; other roles' permissions are unchanged.
2. The boundary checks, in order: session, permission, claim exists, actor is the claim's `assigned_actor_id` (read from the database at call time). Form-token checking stays with the existing `verify_csrf`.
3. The actor comes only from the server-side session; any actor value in form fields, query strings or model output is ignored.
4. A refusal returns a generic message (403), no claim data, creates no run, calls no model and generates no draft.
5. Each refusal with a known actor writes `next_request.denied` with the claim number (if the claim exists) and a reason (`no_permission`, `not_assigned`, `invalid_form_token`, `run_from_other_claim`). A request without a session is recorded in the technical log only.
6. If the denial audit write fails, the request is still refused and a technical-log warning is written.
7. The second adjuster is refused on the first adjuster's claim by the boundary; the first adjuster is allowed.
8. [roles-and-security.md](../roles-and-security.md) states that W3-CR22 is not met, that simulated identity is a proposed exception for the synthetic prototype only, pending confirmation, and lists the limitations in [security section 5](../week-03/security-privacy.md#5-identity-and-the-local-role-picker).

## Failure scenarios

Missing cookie; unknown actor in the cookie; wrong role; another adjuster; claim reassigned between calls; claim not found; forged actor field; audit write failure.

## Testing

Table-driven unit tests of the boundary over every role, the second adjuster and reassignment; audit rows checked for fields and for the absence of holder details, `AS400-*` references and policy numbers. Existing security tests unchanged.

## Technical references

[app/auth.py](../../app/auth.py), [app/domain.py](../../app/domain.py), [app/routes/web.py](../../app/routes/web.py), `record_audit()` in [app/services/common.py](../../app/services/common.py), [tests/conftest.py](../../tests/conftest.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
