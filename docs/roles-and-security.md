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

The UI hides unavailable controls, but `app/auth.py` performs the decisive server check. Tests call forbidden endpoints directly to prove hidden controls are not the security boundary.

## Local session model

The role switcher sets an HTTP-only, same-site cookie containing one committed actor ID. It is a local development convenience, not authentication. It is safe only for the loopback local application with fixture data. A production system would require real identity, session rotation, revocation, and organizational role mapping.

Mutation forms include an HMAC CSRF token bound to the actor ID. Responses include a same-origin Content Security Policy, frame denial, no-referrer policy, content-type protection, and a restrictive browser permissions policy.

## Untrusted content

Evidence titles, sources, bodies, claim notes, filter inputs, and query messages are untrusted. Jinja autoescaping remains enabled; evidence bodies render inside escaped `<pre>` elements. SQL statements use bound parameters. The app does not render user HTML, call a model with tool authority, or send external messages other than the optional Claim Brief model call and the policy-wording embedding call. Policy-wording questions are scrubbed before embedding and stay local (keyword search only) when anything private remains; passages and questions render escaped, and citations are checked on the server (ADR 0007). Evidence text sent to the Claim Brief model is scrubbed, wrapped as untrusted data, and the model's reply is guarded before display (ADR 0006).

## Network boundary

Runtime assets are local. CSP permits connections, forms, scripts, styles, and images only from the same origin, except inline data images if later needed. The only runtime HTTP client is the optional Amazon Bedrock gateway, used by the Claim Brief and, through the FDE gateway only, by policy-wording question embedding (ADR 0007). It is off unless `LOSS_DESK_MODEL_PROVIDER=bedrock` is set, uses credentials from the default AWS credential chain (environment variables, AWS config files, SSO or instance metadata) and never stores them, and sends the allow-listed fields in ADR 0006. Tests never use it. Browser QA must still start each fresh context with external name resolution denied before first navigation; CSP is defense in depth, not proof of the browser harness boundary.
