# Week 3 user stories

Each story names who it helps and the tickets that deliver it. Acceptance criteria live in the tickets ([index](../tickets/README.md#week-3-tickets)).

| ID | Story | Tickets |
|---|---|---|
| US-01 | As an adjuster, I see in one place what evidence is already on file, what is waiting for internal review and who acts, so I can choose the next request without asking for something twice | NR-04 |
| US-02 | As an adjuster, I select the document this claim needs, or the internal follow-up, and get one draft in the approved wording, clearly marked as an AI suggestion that has not been sent | NR-02, NR-07, NR-08, NR-09 |
| US-03 | As an adjuster, I can tell an internal step (an evidence review I am waiting for) from a request to the customer | NR-04 |
| US-04 | As an adjuster, I approve a draft or reject it with a reason, and I can see that nothing was sent and the claim status did not change | NR-09 |
| US-05 | As an adjuster on an overnight partner claim, I am warned, with the reason, when the partner's intake may be unreliable, and the draft does not rely on it | NR-06 |
| US-06 | As an adjuster, when the records cannot establish the next request safely, the claim is decided, or the AI is unavailable, I am told plainly and still see the recorded facts | NR-04, NR-08, NR-09 |
| US-07 | As the claims operations director, I can see what the assistant looked at for each draft: through the adjuster's trace and "why" panel and in an authorized demonstration. Whether I need my own view is pending my and the security engineer's decision | NR-05, NR-09 |
| US-08 | As the claims manager, I approve each scenario and its exact wording in writing before any draft uses it, and nothing is treated as mandatory without my approval | NR-01, NR-04 |
| US-09 | As the security engineer, I can see that the assistant cannot act on another claim, use a tool it was not given, or gain a role: the model is offered no tools, the server checks access before each tool runs, and a refusal or an unexpected tool request from the model stops the run with nothing drafted | NR-02, NR-03, NR-07, NR-08 |
| US-10 | As the security engineer, I know who can read drafts, rejection reasons and traces, where each is stored, and when it is deleted, and expired data is actually deleted | NR-03, NR-05 |
| US-11 | As the AI platform administrator, every tool call is in the audit trail with run, tool, time, authorization, status, latency and actor; technical and access logs hold no claim identifiers; and the identity limitation is stated, not hidden | NR-03, NR-07, NR-08 |
| US-12 | As the AI platform administrator, I see measured latency (successes and failures separately) and cost per run and per claim against the agreed targets, and the budget per claim cannot be exceeded | NR-05, NR-08, NR-10 |
| US-13 | As the client technical lead, `conflict_count` is used only as a human-review flag, with its activation and reason recorded even when no draft is requested, and no effect on status or decisions | NR-06 |
| US-14 | As the program reviewer, I can follow the design in two diagrams and an ADR, and see evaluation results with every failure listed | NR-01, NR-10 |
