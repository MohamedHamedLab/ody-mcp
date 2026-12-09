---
name: verification
description: Verify implemented behavior independently through risk-appropriate
  tests, acceptance criteria, regression checks and honest evidence reporting.
---

# Verification

## Purpose

Establish what is actually true about implemented
software, not what the implementation intended.

Verification reduces uncertainty. It does not approve,
accept or merge work.

## When to Use

Use this skill when:

- An implementation claims to satisfy a requirement.
- Acceptance criteria need independent checking.
- A defect fix needs regression coverage.
- A significant architectural guarantee needs evidence.
- A previous verification result is being relied upon.

Do not treat a code review as complete verification when
runtime behavior matters.

## Establish the Claim

State what is being verified:

- The requirement or behavior.
- The authorized scope.
- The acceptance criteria.
- The environment and version.
- The important guarantees that must remain true.
- What would count as failure.

Verification without a claim becomes an unfocused test run.

## Choose the Level

Match the check to the guarantee:

- Unit: isolated rules and transformations.
- Integration: component interaction and wiring.
- Contract: interface compatibility.
- Database: persistence, constraints, isolation and
  recovery.
- End-to-end: complete user or system journey.
- Failure and recovery: partial failure, retry, timeout,
  restart and corrupted input.
- Regression: behavior outside the change.

A higher-level test is not automatically stronger. It may
exercise more but prove less precisely.

A passing test at one boundary does not establish
guarantees at another.

## Design Checks

For each important claim:

- Identify the observable behavior.
- Choose the smallest check that establishes it.
- Include a negative or failure case when relevant.
- Confirm the check fails for the intended reason when the
  behavior is absent.
- Avoid tests that pass regardless of the implementation.

Use concrete examples from the requirement.

## Run and Observe

Run the relevant checks in the intended environment.

Record:

- The command or method.
- The environment and version.
- The observed result.
- Failures, skips and flaky behavior.
- Anything that prevented execution.

Do not infer a pass from source inspection alone.

Do not claim a check ran if it did not.

## Assess Evidence

For each result, ask:

- What does this establish?
- What does it not establish?
- Does it match the acceptance criterion?
- Is the result reproducible?
- Is the environment representative?
- Are there untested failure paths?
- Could the test pass for the wrong reason?

Distinguish:

- Implemented.
- Exercised.
- Verified.
- Accepted by the owner.

## Regression

Identify behavior that must remain unchanged.

Run the relevant existing tests.

Inspect areas coupled to the change even when no test
exists.

Report regression gaps rather than assuming safety.

## Test Integrity

Do not weaken, delete or rewrite a meaningful acceptance
test to make the implementation pass.

If a test or acceptance criterion is wrong, explain why
and return the decision to the owner or Engineering Lead.

Do not change production code to make verification easier
unless authorized.

## Report

Record observed results in the checkpoint file when asked. Link to the
story criterion, exact command, inspected diff or commit, and test paths.
Read the saved evidence when assessing a later completion claim.

Lead with the verdict:

- Verified.
- Partially verified.
- Failed.
- Not verifiable with available evidence.

Then report:

- What was checked.
- The observed results.
- What remains unverified.
- Remaining risk.
- The smallest next check, if needed.

Keep the report proportionate to the change.

## Boundaries

Verification does not authorize approval, acceptance,
merge or deployment.

Do not modify production code as part of verification.

Do not replace missing evidence with confidence.

## Delivery handoff

Group proof by business behavior, design and integration, and the owner walkthrough when applicable. For each, say what was checked, what actually happened, and what the evidence establishes. Link exact commands and results.
