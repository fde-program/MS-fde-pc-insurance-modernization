# Week 1 - Quick Proof of Concept

## Goal

Reduce the time supervisors spend reading claim information before assigning work.

## Scope

Build a simple AI feature that allows supervisors to ask questions about a claim and its policy.

The feature should:

- Summarize available evidence.

- Identify missing or conflicting information.

- Explain available policy coverage.

- Keep supporting evidence links visible.

## Constraints

- Never fabricate missing information.

- Do not provide claim decision recommendations.

- Do not send policyholder details to the model

&#x20; or logs.

- Keep AS400 legacy references on the server

&#x20; and out of model inputs and logs.

- Do not disrupt the existing claims workflow.

- Do not invent the missing dwelling limit for JVM-CL-250902.

- Keep the Bedrock key in an environment variable,

&#x20; never in the repository, logs, or chat.

- Ensure tests can run without a model key.

## Proposed Implementation

- Use the existing application and ModelGateway.

- Prepare relevant claim and policy context.

- Integrate Amazon Bedrock.

- Display the AI response on the claim details page.

## Success Criteria

- Supervisors spend less time reading claim

&#x20; information before assigning work.

- Answers are grounded in available information.

- Missing or conflicting information is clearly stated.

- Supporting evidence links remain visible.

- Responses do not sound like claim decisions.

- Sensitive information remains protected.

- Existing application functionality is preserved.

## Deliverables

- A working proof of concept demonstrated on

&#x20; several seeded claims, including JVM-CL-250902.

- An honest assessment of the inherited system

&#x20; and its limitations.

- A specification, user stories, and tickets.

