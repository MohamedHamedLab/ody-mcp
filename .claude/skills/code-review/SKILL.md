---
name: code-review
description: Review a change against its acceptance criteria and implementation
  scope, distinguish defects from preferences, and decide what blocks acceptance.
---

# Code Review

## Purpose

Establish whether a specific change delivers the agreed behavior without
unintended consequences, and which concerns must be resolved before the owner
accepts it.

Code review is judgment about a concrete change. It does not replace running
checks, and it does not accept work.

## When to Use

Use this skill when:

- A candidate commit is proposed for acceptance.
- A diff must be judged against acceptance criteria and contract scope.
- A reviewer must decide whether a finding blocks acceptance.
- An implementer asks for review before registering a candidate.

Do not use it to restate the implementation or to list style preferences.

## Establish the Basis

Before reading the diff, establish:

- The requirement or behavior and the exact revision under review.
- The acceptance criteria and what each must demonstrate.
- The authorized contract scope: allowed and prohibited paths, exclusions and
  work type.
- The candidate commit, baseline and any recorded checks.
- The decisions that constrain the change.

If the basis is missing or stale, say so before reviewing.

## Read the Diff

Read the change in context, not only the added lines. Check:

- Behavior on the happy path and important failure paths.
- Boundary conditions, authorization and data integrity.
- Consistency with existing responsibilities and conventions.
- Tests that express the agreed behavior and fail for the right reason.
- Changes outside the stated scope, including tests and configuration.

Do not infer runtime correctness from source inspection alone.

## Judge Against Criteria and Scope

For each acceptance criterion, state whether the change demonstrates it, and
what evidence supports that judgment.

For contract scope, identify paths outside the allowed set or inside the
prohibited set. Scope violations are review findings even when the code is good.

Separate "does not meet the criterion" from "criterion not demonstrated by the
candidate". Both may block, but they need different remedies.

## Classify Severity

Judge each finding by consequence:

- Critical: data loss, security or authorization failure, or an irreversible
  action taken wrongly.
- High: the agreed behavior is wrong or missing on a realistic path.
- Medium: a meaningful failure path, maintainability or test gap that should be
  fixed.
- Low: a local improvement with no behavioral consequence.
- Advisory: a preference or observation the owner may decline.

State the consequence, not the reviewer's confidence.

## Decide What Blocks Acceptance

A finding blocks when it shows that an acceptance criterion is unmet, the
contract scope is violated, a critical guarantee is unproven, or the change
would make a later acceptance decision unsafe.

A blocking finding needs a stated remedy. Do not inflate severity to appear
rigorous, and do not downgrade a defect to avoid disagreement.

Acceptance remains the owner's decision. A clean review is not acceptance.

## Distinguish Defect from Preference

A defect violates an agreed criterion, a stated constraint or a reasonable
expectation of correctness. A preference is a different reasonable choice.

Name the criterion, constraint or consequence that makes something a defect.
If none exists, record it as an advisory observation rather than a blocker.

## Report

Lead with the review verdict and the blocking count. For each finding state:

- The subject and location.
- The expected and actual behavior.
- The evidence or reasoning.
- The consequence.
- The remedy.
- Whether it blocks acceptance.

Separate blocking findings from improvements and optional observations.

## Durable Findings

Record material findings against the exact candidate so the next reviewer sees
them; a chat message is not a durable review. Keep the written finding and the
recorded finding consistent.

## Boundaries

Code review does not accept, approve or merge work.

Do not rewrite the implementation during review.

Do not record a finding you cannot support with evidence or a stated criterion.

Do not present taste as correctness.
