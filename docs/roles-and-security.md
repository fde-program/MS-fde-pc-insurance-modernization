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

Evidence titles, sources, bodies, claim notes, filter inputs, and query messages are untrusted. Jinja autoescaping remains enabled; evidence bodies render inside escaped `<pre>` elements. SQL statements use bound parameters. The app does not render user HTML, call a model with tool authority, or send external messages.

## Network boundary

Runtime assets are local. CSP permits connections, forms, scripts, styles, and images only from the same origin, except inline data images if later needed. The application contains no runtime HTTP client. Browser QA must still start each fresh context with external name resolution denied before first navigation; CSP is defense in depth, not proof of the browser harness boundary.
