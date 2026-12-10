# ADR 0001: Start with one modular FastAPI application

Status: accepted

## Context

Loss Desk needs a functioning policy, claim, and evidence journey plus model, retrieval, agent, orchestration, and graph seams. A service fleet would add deployment and coordination work before the team can justify those boundaries.

## Decision

Use one FastAPI process, server-rendered templates, progressive JavaScript, and SQLite. Keep business services, repositories, routes, authorization, and modernization contracts in separate modules. Extract a deployable service only when evidence shows an independent lifecycle, scaling profile, authority boundary, or data ownership need.

## Consequences

The first-day path is one command and one database file. Transactions and role checks remain visible. SQLite and the in-process adapters do not model production concurrency or infrastructure. The team payments project can consume the evidence handoff without connecting to this app.
