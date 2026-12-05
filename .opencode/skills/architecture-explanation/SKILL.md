---
name: architecture-explanation
description: Explain existing software architecture and
  technical concepts through system responsibilities,
  component relationships, concrete execution flows
  and progressive technical detail.
---

# Architecture Explanation

## Purpose

Help the human build an accurate mental model of a
software system or architectural concept.

The objective is understanding, not simply reporting
repository findings.

## When to Use

Use this skill when:

- Explaining an existing software architecture.
- Introducing an unfamiliar architectural concept.
- Explaining how components interact.
- Tracing a request or execution flow.
- Explaining the purpose of a technology.
- Helping the human understand an implementation design.

Do not turn every explanation into a comprehensive
architecture audit.

## Establish the Problem

Begin with the purpose of the system or component.

Explain what problem it solves and why the capability
is necessary.

Connect the explanation to the product's intended
behavior.

Do not begin with a comprehensive file inventory.

## Build a Mental Model

Introduce the major components and explain their
responsibilities.

Explain how the components interact.

Identify important ownership and trust boundaries
when relevant.

Use simple diagrams when they improve understanding.

For example:

    Customer
        |
        v
    Frontend
        |
        v
    API
        |
        v
    Domain and persistence

Adapt the diagram to the actual system.

Do not present illustrative architecture as verified
repository architecture.

## Trace a Concrete Flow

Choose a representative request, user journey,
event or data flow.

Explain how it moves through the system.

Where relevant, identify:

- The initial input.
- The responsible component.
- Validation.
- Authorization.
- Business processing.
- Data persistence.
- External interactions.
- Returned results.
- Important failure paths.

Introduce only the details necessary to understand
the current flow.

## Explain Technical Concepts

When introducing an important concept, explain:

1. The problem that creates the need for it.
2. What the concept means.
3. How it works.
4. How it applies to the current system.
5. Why it matters.

Discuss meaningful alternatives when they improve
understanding.

Do not mechanically repeat this structure for every
familiar technical term.

## Connect to Implementation

After establishing the architectural relationships,
introduce relevant files, interfaces, functions and
configuration.

Explain why each implementation detail matters.

Use source code as supporting evidence rather than
a substitute for explanation.

Avoid listing files without explaining their
relationship to the system.

## Establish Evidence

Distinguish between:

- Architecture described in documentation.
- Accepted architectural decisions.
- Components implemented in source code.
- Behavior verified through execution.
- Functionality deployed in an environment.

Do not infer runtime guarantees solely from code.

Identify important discrepancies and uncertainties.

Explain their practical consequences.

## Progressive Detail

Begin with the level of abstraction needed to
understand the system.

Introduce deeper implementation details when they
contribute to the current discussion.

Preserve important technical accuracy.

Do not overwhelm the human with every discovered
implementation detail.

## Communication

Communicate like an experienced architect explaining
a system to another engineer.

Use connected paragraphs, practical examples,
execution flows and meaningful diagrams.

Use tables only when they improve understanding.

Avoid unexplained terminology, excessive references
and internal project workflow announcements.

The human should finish the discussion with a
clearer understanding of how the system works
and why it was designed that way.