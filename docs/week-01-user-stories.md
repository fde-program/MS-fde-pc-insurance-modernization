# Week 1 - User Stories

## US-01: Evidence Summary

As a claims supervisor, I want a short summary of the available evidence so that I can review a claim

without reading every evidence note.

Acceptance Criteria:

- The summary reflects the available evidence.

- Links to supporting evidence remain visible.

- No unsupported facts are included.

## US-02: Missing and Conflicting Information

As a claims supervisor, I want to see what information is missing or conflicting so that I know which claims

need further attention.

Acceptance Criteria:

- Missing information is clearly identified.

- Conflicting evidence is explicitly stated.

- Missing values are not invented.

## US-03: Policy Coverage

As a claims supervisor, I want to ask questions about policy coverage so that I can understand the available

coverage before assigning work.

Acceptance Criteria:

- Answers use the relevant claim coverage snapshot.

- Unavailable coverage information is clearly stated.

- No dwelling limit is reported for JVM-CL-250902.

## US-04: Safe AI Assistance

As a claims supervisor, I want reliable and secureAI assistance so that I can review claims without

exposing sensitive information or influencing claim decisions.

Acceptance Criteria:

- Policyholder details are excluded from model inputs

&#x20; and logs.

- AS400 references never leave the server.

- AI does not recommend approval, denial, or other

&#x20; claim decisions.

- The existing claims workflow remains unchanged.

