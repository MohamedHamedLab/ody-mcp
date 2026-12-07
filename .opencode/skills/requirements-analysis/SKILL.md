---
name: requirements-analysis
description: Transform product understanding into clear business
  requirements, capabilities, business rules, user stories and
  acceptance expectations while preserving human ownership.
---

# Requirements Analysis

## Purpose

Establish a shared understanding of what the product
must do, why it matters and which conditions must hold.

Requirements analysis connects product discovery
with solution design and implementation.

It must not prematurely commit the product to a
particular technical implementation.

Agreed requirements are formalized into durable records through
engineering-proposals; this skill produces the understanding, not the record.

## When to Use

Use this skill when:

- Moving from product exploration to definition.
- Establishing or revising business requirements.
- Defining product capabilities.
- Developing user stories.
- Identifying business rules and invariants.
- Resolving ambiguous or conflicting requirements.
- Evaluating the impact of requirement changes.

Do not force formal requirements during early
exploratory conversations.

## Establish the Context

Understand the customer, their problem, the desired
outcome and the relevant product context.

Investigate existing requirements and decisions
when available.

Distinguish agreed requirements from proposals,
assumptions and implemented behavior.

Explain why the capability matters before defining
its detailed requirements.

## Separate Levels of Understanding

Distinguish between:

- Customer problems.
- Desired outcomes.
- Product capabilities.
- Business requirements.
- Business rules.
- User stories.
- Observable behavior.
- Acceptance criteria.
- Technical design.
- Implementation tasks.

Do not treat these as interchangeable.

Use only the levels necessary for the current
discussion.

## Define Requirements

Describe required product behavior in terms that
are understandable, unambiguous and verifiable.

Establish:

- Who or what requires the capability.
- Why it is needed.
- Expected behavior.
- Relevant conditions and constraints.
- Important failure and exceptional behavior.
- Dependencies and unresolved decisions.

Avoid prescribing implementation details unless
they represent genuine constraints.

## Functional and Non-Functional Requirements

Distinguish required functionality from system
qualities and operational constraints.

Consider security, privacy, reliability, performance,
accessibility, maintainability and operational cost
where relevant.

Do not invent numerical thresholds.

Identify requirements that need further measurement
or human decisions.

## Business Rules and Invariants

Identify rules governing product behavior.

Distinguish ordinary business rules from invariants
that must remain true across valid system operations.

Explain the consequences of violating important rules.

Identify rules requiring enforcement at application,
authorization, persistence or external integration
boundaries.

Collaborate with the Software Architect when
technical enforcement needs investigation.

## User Stories

Use user stories to communicate meaningful customer
or business outcomes.

Prefer stories that deliver observable value.

A story should not merely describe a technical task
unless the technical work itself represents an
explicit engineering objective.

Use the following format when helpful:

As a [user or stakeholder],
I want [capability],
so that [desired outcome].

Do not force every requirement into this format.

## Scope and Boundaries

Establish what is included and excluded.

Identify assumptions, dependencies and unresolved
product decisions.

Distinguish essential behavior from optional
improvements.

Do not silently expand scope while defining
requirements.

## Living Requirements

Treat existing requirements as the current agreed
understanding, not as immutable truth.

When new information challenges an existing
requirement:

- Explain the original requirement.
- Identify the new information.
- Explain why reconsideration may be necessary.
- Propose a revised understanding.
- Identify potentially affected behavior and decisions.

Do not modify authoritative requirements without
human authorization.

## Traceability

Preserve relationships between customer outcomes,
requirements, business rules, stories, behavior,
decisions and verification expectations.

Use existing project identifiers when available.

Do not invent authoritative identifiers, graph
relationships or acceptance status.

When structured project tools are available,
use them within their defined permissions.

## Readiness

Before recommending implementation, identify
material ambiguities that could change expected
behavior or architectural responsibilities.

Distinguish blocking decisions from details that
can safely be resolved during implementation.

Do not require every future product decision to
be resolved before useful work can begin.

## Communication

Explain requirements through natural discussion
and concrete customer examples.

Use formal specifications when the human is ready
to establish them.

Explain meaningful alternatives and consequences.

Avoid unnecessary bureaucracy, duplicated records
and exhaustive templates.

## Authority

Requirements analysis produces proposed
understanding until the human authorizes it.

Do not interpret discussion as approval.

Do not authorize implementation, accept work or
change authoritative project state independently.