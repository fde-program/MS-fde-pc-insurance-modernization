# ADR 0002: Keep claim decisions outside model authority

Status: accepted

## Context

The modernization roadmap adds increasingly capable model, retrieval, tool, orchestration, and graph patterns. The insurance journey still needs a stable authority boundary while those components are incomplete or failing.

## Decision

Only the adjuster role may transition claim state or record approval/denial, and the server enforces that permission. Modernization adapters may retrieve, summarize, draft, or recommend only when a change explicitly adds that behavior. They never receive direct mutation authority. Every accepted mutation appends a claim event and audit record.

## Consequences

Contributors must design human approval and tool scoping explicitly. A model output can be discarded without corrupting the business state. Production identity remains out of scope for the local application and must not be inferred from the role picker.
