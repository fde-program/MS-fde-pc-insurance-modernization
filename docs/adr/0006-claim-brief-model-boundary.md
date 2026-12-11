# ADR 0006: The Claim Brief model boundary

Status: accepted (Week 1 proof of concept)

## Context

Supervisors read every evidence note before assigning work, and the queue
doubles after a wind event. The client asked for a quick proof of concept: give
a model a claim and its coverage, ask a few questions, and see the answers. The
client also set firm limits: the tool must never lean toward a claim decision,
must never invent the missing dwelling limit on JVM-CL-250902, and must keep
policyholder details and `AS400-*` case references inside Juniper Vale. When the
model is unavailable, the desk must keep working with an unmistakable notice.

ADR 0002 already keeps claim decisions with people. `Repositories.get_claim()`
returns the holder name, address, loss location, `AS400-*` reference and live
policy coverage, none of which may reach a model.

## Decision

- The Claim Brief informs and never decides. It has no tools, writes nothing,
  stores no model output, and cannot change claim state.
- Recorded facts (evidence, attention flags, frozen coverage) are built
  deterministically from Loss Desk data and are shown in every state
  (`app/modernization/claim_brief.py`).
- The model sees only an allow-list: loss type, incident date, claim status,
  the scrubbed claim summary, frozen coverage lines (amount or `NOT MIGRATED`)
  and, per evidence record, an alias (E1, E2, ...) with its scrubbed title,
  category, review status, source and body. Names, addresses, locations,
  `AS400-*` references, `JVM-*` numbers, staff names and live coverage are never
  sent. Instructions travel in a separate field; evidence is wrapped as
  untrusted data (`app/modernization/claim_brief_model.py`).
- Every response passes a deterministic output guard before display. Any
  failed check withholds the whole response: invalid shape, missing or unknown
  citations, a conflict citing fewer than two records, an amount not in the
  facts, decision language, or an echo of a private value. Aliases are mapped
  back to evidence numbers on the server.
- Generation runs only when a person presses the button, at most once per user
  and claim per 15 seconds. Each request logs one metadata-only line; a provider failure adds one warning naming the reason.
- The provider is Amazon Bedrock through the existing `ModelGateway` contract
  (`app/modernization/bedrock.py`). It is off by default; credentials come
  only from the default AWS credential chain and are never stored; every failure becomes the
  fallback notice with a named reason.

## Consequences

The page has three visibly different states: AI answers (badge, icon, double
border, citations), withheld, and fallback. The guard is strict: a correct
answer that quotes evidence containing words such as "cover" or "payment" is
withheld, which errs toward safety. Explicit currency amounts ("$99", "99 dollars")
are checked at any size against the currency amounts in the facts. Known guard
limits: amounts spelled out in words, numbers under 100 written without a currency
marker, and numbers that also appear elsewhere in the facts (for example a year)
are not caught. Decision language is a word and phrase
list, so a paraphrase outside it is not caught. Scrubbing is pattern-based and may miss
unusual spellings of private values. Live behaviour depends on the model and is
measured by hand (see `docs/week-01/evaluation.md`); offline tests use fake
gateways only.
