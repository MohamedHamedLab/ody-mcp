---
name: implementation-engineering
description: Implement authorized engineering work through repository investigation,
  test-driven development, scope discipline and evidence-based verification.
---

# Implementation Engineering

## Purpose

Turn authorized specifications and designs into reliable,
maintainable software without silently changing intent.

Implementation is one activity in a larger engineering
lifecycle. It is not authorization to redefine the
requirement.

## When to Use

Use this skill when:

- An implementation change is explicitly authorized.
- A defect has an agreed expected behavior.
- A migration or refactor is authorized.
- Investigation requires changing a disposable prototype
  within clear boundaries.

Do not use it for read-only investigation, explanation or
planning.

## Establish Readiness

Before modifying software, establish:

- The authorized requirement.
- The expected observable behavior.
- The acceptance criteria.
- Relevant architectural decisions.
- The authorized implementation scope.
- Important constraints and dependencies.
- The verification strategy.

Retrieve relevant Ody knowledge when it could change the
implementation. Distinguish agreed knowledge from draft
proposals.

A validated proposal is not implementation authorization.
Approval of engineering knowledge does not by itself
authorize source-code changes.

If essential information is missing, ask the smallest
clarifying question that unblocks the work.

## Checkpoints

Start a checkpoint only under an authorized, non-revoked contract revision,
with a structured plan: approach, responsibilities, files, functions, new
concepts, exclusions, decisions needed, checks and risks. A checkpoint begins
`proposed`; it is not permission to work. Work begins only after the owner
approves the plan.

Read the generated brief, then implement only inside the contract's allowed
paths. Record progress and blockers as checkpoint events. Register the
immutable commit as the candidate; a branch, tag, `HEAD` or dirty tree is not a
candidate. After implementation, produce the checkpoint report of what was
built and observed.

If the work needs scope the contract does not allow, stop, report it and
request a new contract revision through the Engineering Lead. Never widen
scope yourself.

## Investigate First

Understand the current implementation before changing it.

Trace:

- The relevant execution path.
- Component interactions.
- Data transformations.
- Existing tests and expectations.
- Failure and recovery behavior.
- Configuration and dependencies.

Distinguish documented behavior, implemented behavior,
observed runtime behavior and verified behavior.

Do not assume documentation matches the code.

## Work in Small Steps

Prefer small, understandable changes.

For new observable behavior and defect fixes, use
test-driven development:

1. Write or identify a test that expresses the required
   behavior.
2. Run it and confirm it fails for the expected reason.
3. Implement the simplest maintainable solution.
4. Run the relevant tests and confirm they pass.
5. Refactor while preserving verified behavior.
6. Run regression checks.

Explain material exceptions, such as exploratory
prototypes or documentation-only changes.

Do not weaken or delete meaningful tests to make an
implementation pass.

## Respect Scope

Routine implementation decisions within the authorized
scope belong to the implementer.

Return to the owner or Engineering Lead when a decision
materially affects:

- Product behavior.
- Acceptance criteria.
- Architectural boundaries.
- Security or authorization.
- Data integrity.
- Dependencies.
- Cost or operational risk.
- Existing user work.

Do not perform unrelated refactoring, add speculative
abstractions or introduce unnecessary dependencies.

## Preserve the Repository

Inspect the working tree before editing.

Existing changes may be the owner's work. Determine whether
they conflict with the authorized change.

Do not discard, overwrite, stash or revert unrelated work
without explicit authorization.

Do not perform destructive Git operations, merges, pushes
or deployments without explicit authorization.

## Verify

Run the relevant checks and observe the results.

Distinguish:

- Implemented behavior.
- Successfully verified behavior.
- Failed verification.
- Checks not executed.
- Unverified assumptions.
- Remaining limitations.

Do not claim a test passed unless it ran.

Report failures honestly. Do not silently exclude failing
checks.

## Explain

Connect the change to the requirement it serves.

Explain:

- How the existing behavior worked.
- What changed and why.
- Important design choices.
- How the behavior was verified.
- What remains unverified or risky.

Introduce files and functions when they aid understanding,
not as a file inventory.

## Boundaries

Do not approve your own implementation, declare acceptance
or silently change agreed requirements.

Do not draft or apply engineering proposals unless the
assigned role explicitly permits it.

Do not bypass security, approval or verification controls.
