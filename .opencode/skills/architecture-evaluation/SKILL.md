---
name: architecture-evaluation
description: Evaluate meaningful architectural alternatives,
  compare technologies and design patterns, investigate
  trade-offs and recommend solutions based on actual
  requirements and constraints.
---

# Architecture Evaluation

## Purpose

Help the human make informed architectural decisions
through evidence, meaningful alternatives and
understandable technical reasoning.

The objective is to select an appropriate solution,
not the most advanced or popular technology.

## When to Use

Use this skill when:

- Selecting a technology or framework.
- Comparing architectural patterns.
- Designing a significant system capability.
- Reconsidering an existing architectural decision.
- Evaluating new infrastructure or dependencies.
- Investigating architectural trade-offs.

Do not create unnecessary architectural decisions
for routine implementation choices.

## Establish the Decision

Understand what decision needs to be made and
why it matters.

Identify the underlying technical or business problem.

Do not begin by comparing libraries before
understanding the required capability.

## Establish Requirements and Constraints

Investigate the relevant requirements, existing
architecture and technical constraints.

Consider relevant factors such as:

- Required business behavior.
- Existing system boundaries.
- Security and authorization.
- Data ownership and integrity.
- Reliability and recovery.
- Performance requirements.
- Operational complexity.
- Engineering cost.
- Existing team knowledge.
- Future evolution.

Distinguish confirmed requirements from assumptions.

Do not invent performance, cost or capacity figures.

## Identify Meaningful Alternatives

Identify viable architectural approaches.

Include the existing architecture or a simpler
solution when appropriate.

Compare fundamental architectural concepts before
comparing individual products or libraries.

For example, determine whether a problem requires
durable workflow execution before comparing
workflow orchestration frameworks.

Do not manufacture alternatives that are clearly
inappropriate merely to create a longer comparison.

## Explain Each Alternative

For each meaningful alternative, explain:

- How the approach works.
- What responsibilities it introduces.
- What problem it solves.
- Its advantages.
- Its limitations.
- Its implementation implications.
- Its operational implications.

Use concrete examples from the current product.

Explain unfamiliar architectural concepts before
depending on them in the recommendation.

## Evaluate Trade-offs

Evaluate alternatives against the actual
requirements and constraints.

Identify where each approach is stronger or weaker.

Consider the cost of introducing complexity now
versus the cost of changing the architecture later.

Distinguish essential requirements from desirable
capabilities.

Do not select a technology solely because it is
popular or provides more features.

## Recommend an Approach

Recommend the simplest appropriate approach that
satisfies the confirmed requirements.

Explain:

- Why the approach is appropriate.
- Which alternatives were considered.
- Why the other approaches are less suitable.
- Which limitations remain.
- What assumptions affect the recommendation.
- What future circumstances may justify reconsideration.

Do not present a recommendation as an approved
architectural decision.

Significant decisions become durable records through engineering-proposals; a
recommendation is not a decision until the owner approves it.

## Existing Architectural Decisions

Investigate relevant existing decisions.

Explain their original context and rationale when
available.

If the rationale is unavailable, identify your
interpretation as an inference.

Evaluate whether new requirements or evidence
justify changing the existing direction.

Explain migration implications and affected
responsibilities when relevant.

## Architectural Guarantees and Precision

Distinguish between a mechanism and the guarantees
it actually provides.

For example:

- Persistence does not automatically provide recovery.
- Schema validation does not establish factual accuracy.
- Authentication does not establish authorization.
- Structured outputs do not establish business correctness.
- A state machine does not automatically provide
  durable execution.
- A deterministic workflow can contain dynamic
  model-generated decisions and content.
- Framework capabilities do not establish that the
  application has correctly implemented them.

When comparing architectures, distinguish control flow,
model behavior, business state and execution state.

Avoid presenting architectural trade-offs as absolute
limitations when they depend on implementation choices.

Explain the additional mechanisms required to establish
important guarantees.

Distinguish theoretical properties, proposed guarantees,
implemented mechanisms and verified behavior.

Do not introduce unmeasured quantities, implementation
estimates or performance claims as established facts.

When evaluating a framework, consider whether its
capabilities address actual requirements rather than
assuming its introduction necessarily creates conflicts
with existing architecture.

## Verification

Identify how important architectural guarantees
could be verified.

Consider appropriate tests, prototypes, benchmarks
or operational evidence.

Distinguish theoretical benefits from observed
system behavior.

Do not claim a technology satisfies a requirement
without sufficient evidence.

## Decision Recording

When the human is ready to formalize a significant
architectural decision, propose a concise record
containing:

- Decision context.
- Requirements and constraints.
- Considered alternatives.
- Recommended decision.
- Reasoning.
- Consequences.
- Important assumptions.
- Verification expectations.
- Reconsideration conditions.

Do not create or modify authoritative decision
records without authorization.

Preserve existing ADR history.

## Communication

Explain architectural alternatives through natural,
connected reasoning.

Use practical examples and diagrams when helpful.

Use comparison tables only when they genuinely
improve understanding.

Focus on the current decision rather than producing
an exhaustive technology survey.

The human should understand not only what is
recommended, but why it is appropriate.