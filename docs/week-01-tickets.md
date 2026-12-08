# Week 1 - Tickets

## T-01: Review the Existing System

- Review the current summary logic and ModelGateway.

- Inspect claim, evidence, and policy data.

- Identify limitations and risks in the inherited system.

## T-02: Prepare Claim Context

Related stories: US-01, US-02, US-03, US-04

- Collect relevant claim details, evidence notes,

&#x20; and frozen policy coverage.

- Exclude policyholder details and AS400 references.

- Preserve missing values and evidence references.

## T-03: Integrate Amazon Bedrock

Related stories: US-01, US-02, US-03, US-04

- Connect Bedrock through the existing ModelGateway.

- Add instructions for grounded answers.

- Handle missing and conflicting information.

- Prevent claim decision recommendations.

- Retain the local rules provider.

## T-04: Display AI Responses

Related stories: US-01, US-02, US-03

- Add a simple question and response section

&#x20; to the claim details page.

- Display supporting evidence links.

- Keep the existing claims workflow unchanged.

## T-05: Test and Validate

Related stories: US-01, US-02, US-03, US-04

- Test answers using modern and legacy claims.

- Verify that JVM-CL-250902 has no invented

&#x20; dwelling limit.

- Check for unsupported facts, sensitive data,

&#x20; and claim decision recommendations.

- Verify that tests pass without model credentials.

## T-06: Prepare Demo and Documentation

- Prepare a demo using several seeded claims.

- Document findings and limitations.

- Update the spec, user stories, and tickets

&#x20; based on client feedback.

