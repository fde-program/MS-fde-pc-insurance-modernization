# Roles, authority, and local security

## Role matrix

| Capability | Service representative | Adjuster | Evidence reviewer | Technical lead |
| --- | --- | --- | --- | --- |
| Read policy and claim | Yes | Yes | Yes | Yes |
| Record first notice | Yes | No | No | No |
| Append evidence | Yes | Yes | Yes | No |
| Verify or reject evidence | No | No | Yes | No |
| Change claim state | No | Yes | No | No |
| Approve or deny claim | No | Yes | No | No |
| Read system evidence | No | No | No | Yes |
| Use the next-request assistant (Week 3) | No | Only on claims assigned to them | No | No |

The UI hides unavailable controls, but `app/auth.py` performs the decisive server check. Tests call forbidden endpoints directly to prove hidden controls are not the security boundary.

## Local session model

The role switcher sets an HTTP-only, same-site cookie containing one committed actor ID. It is a local development convenience, not authentication. It is safe only for the loopback local application with fixture data. A production system would require real identity, session rotation, revocation, and organizational role mapping.

Mutation forms include an HMAC CSRF token bound to the actor ID. Responses include a same-origin Content Security Policy, frame denial, no-referrer policy, content-type protection, and a restrictive browser permissions policy.

### Simulated identity in the Week 3 assistant

The requirement that audit records carry an actor ID from an authenticated, signed-in session (W3-CR22) is **not met** by this application. The local role picker is a **proposed exception for the synthetic local prototype and its demo only, pending the AI platform administrator's confirmation**. It does not cover real users, real data or any deployment. Limitations:

- No credentials: anyone who reaches the app can choose any actor, including the adjuster.
- The cookie holds the raw actor ID without a signature. Signing it would not help while `POST /session` accepts any actor.
- The form token is a fixed HMAC per actor, and the secret has a hard-coded default.
- The cookie lasts 8 hours, with no rotation, revocation or server-side session.

An actor ID in the audit log is therefore the role that was chosen, not a verified person. Details: [Week 3 security, section 5](week-03/security-privacy.md#5-identity-and-the-local-role-picker).

## Claim-level access for the next-request assistant

`app/modernization/next_request_access.py` is the one boundary for the assistant's routes, tools, save step and review. In order, it checks the session actor, the `draft_next_request` permission (adjuster only), that the claim exists, and that the actor is the claim's assigned adjuster. All of it is read from the database on each call. Nothing about the claim is read until the permission is confirmed. Form actions then check the form token.

- A refusal is a generic 403 with no claim data; a claim that does not exist gives the same answer. Without a session it is a 401.
- Refusals of a known actor are recorded as `next_request.denied` with the reason and, if the claim exists, its number. Requests without a session appear in the technical log only. The claim's stored number is looked up for that record only after the refusal is decided. If the lookup or the record fails, the request is still refused and the technical log says so.
- The assigned-adjuster rule is a working assumption, not yet confirmed by the security engineer.
- **It covers the assistant only.** The existing claim page and `GET /api/claims/{claim_number}` stay readable by every role, as in the role matrix.

## Untrusted content

Evidence titles, sources, bodies, claim notes, filter inputs, and query messages are untrusted. Jinja autoescaping remains enabled; evidence bodies render inside escaped `<pre>` elements. SQL statements use bound parameters. The app does not render user HTML, call a model with tool authority, or send external messages other than the optional Claim Brief model call and the policy-wording embedding call. Policy-wording questions are scrubbed before embedding and stay local (keyword search only) when anything private remains; passages and questions render escaped, and citations are checked on the server (ADR 0007). Evidence text sent to the Claim Brief model is scrubbed, wrapped as untrusted data, and the model's reply is guarded before display (ADR 0006).

## Network boundary

Runtime assets are local. CSP permits connections, forms, scripts, styles, and images only from the same origin, except inline data images if later needed. The only runtime HTTP client is the optional Amazon Bedrock gateway, used by the Claim Brief and, through the FDE gateway only, by policy-wording question embedding (ADR 0007). It is off unless `LOSS_DESK_MODEL_PROVIDER=bedrock` is set, uses credentials from the default AWS credential chain (environment variables, AWS config files, SSO or instance metadata) and never stores them, and sends the allow-listed fields in ADR 0006. Tests never use it. Browser QA must still start each fresh context with external name resolution denied before first navigation; CSP is defense in depth, not proof of the browser harness boundary.
