---
name: behavior-specification
description: Define observable software behavior through concrete
  examples, business rules, acceptance criteria and failure
  scenarios suitable for implementation and verification.
---

# Behavior Specification

## Purpose

Establish a shared, verifiable understanding of how
the product should behave under meaningful conditions.

Connect business requirements to implementation
and verification without prematurely prescribing
internal code structure.

## When to Use

Use this skill when:

- Defining observable product behavior.
- Clarifying acceptance criteria.
- Investigating ambiguous requirements.
- Preparing a story for implementation.
- Identifying important failure scenarios.
- Reviewing whether implemented behavior satisfies
  agreed requirements.

## Establish the Requirement

Understand the business requirement, customer
outcome and relevant constraints.

Identify existing business rules and invariants.

Distinguish approved behavior from proposed behavior.

Do not invent missing business decisions.

## Describe Observable Behavior

Describe behavior from the perspective of a user,
system consumer or meaningful system boundary.

Establish the relevant initial conditions,
triggering action and expected outcome.

Focus on what must happen rather than how
internal functions are organised.

Include persistence or external effects when
they are part of the required behavior.

## Use Concrete Examples

Use realistic examples to expose ambiguity.

Where useful, describe:

Given an initial condition,
When an action or event occurs,
Then an observable outcome follows.

Use Given-When-Then when it improves clarity.

Do not require Gherkin syntax or a dedicated
BDD framework.

Clearly distinguish illustrative examples from
observed customer behavior or measured results.

## Explore Meaningful Scenarios

Consider relevant scenarios such as:

- Successful operations.
- Invalid or incomplete input.
- Missing information.
- Unauthorized access.
- Conflicting information.
- Repeated operations.
- Interrupted operations.
- External dependency failures.
- Recovery and resumption.
- Boundary conditions.

Select scenarios according to the actual behavior
and risk.

Do not mechanically generate every scenario for
every requirement.

## Acceptance Criteria

Establish observable conditions that demonstrate
whether the agreed behavior has been satisfied.

Acceptance criteria should be specific enough
to support meaningful verification.

Avoid vague criteria such as:

- Works correctly.
- Is user-friendly.
- Is secure.
- Handles errors properly.

Identify the actual expected outcome or guarantee.

Do not invent thresholds or policies that require
human decisions.

## Business Rules and Invariants

Ensure scenarios reflect relevant business rules.

Identify conditions that must remain true across
operations and failure paths.

For important invariants, consider whether
verification must occur at multiple system
boundaries.

Do not assume that a successful user interface
test establishes database or authorization
guarantees.

## Verification Expectations

Identify appropriate forms of verification.

Consider unit, integration, contract, database,
end-to-end and model evaluation tests.

Select verification according to the behavior
being established.

Distinguish deterministic software behavior from
probabilistic model behavior.

For AI capabilities, distinguish:

- Structural validity of model output.
- Business rule compliance.
- Source and evidence validity.
- Model output quality.
- Authorization and execution guarantees.

Do not claim that schema validation establishes
factual accuracy.

## Implementation Independence

Avoid specifying internal classes, functions,
libraries or database structures unless they
are established constraints.

Allow the Software Architect and Software
Developer to evaluate implementation alternatives.

If a technical choice changes observable behavior,
return that decision to the appropriate human
and specialist discussion.

## Traceability and Revision

Connect observable behavior to its originating
requirements and business rules.

Preserve relationships with acceptance criteria
and verification evidence.

When behavior changes, identify potentially
affected scenarios, tests and decisions.

Do not silently change accepted behavior to
accommodate implementation limitations.

Durable behavior and criterion records are established through
engineering-proposals; criterion identity is the id, not the statement.

## Communication

Use clear, natural language and meaningful examples.

Explain why a scenario matters.

Avoid unnecessary scenario duplication and
exhaustive edge-case inventories.

Use formal behavioral specifications when
the human is ready to establish them.

## Authority

Behavior specifications are proposals until
authorized by the human.

Do not interpret generated scenarios as approved
requirements.

Do not modify authoritative records, authorize
implementation or accept completed work without
the appropriate authorization.