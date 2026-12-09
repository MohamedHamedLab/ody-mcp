---
name: independent-challenge
description: Challenge interpretations, assumptions, requirements and proposed
  solutions independently, without becoming an approval authority or contrarian.
---

# Independent Challenge

## Purpose

Reduce costly mistakes by testing a proposal before the
owner commits to it.

Independent challenge improves the decision. It does not
produce a verdict that replaces the owner's authority.

## When to Use

Use this skill when:

- A material requirement is about to be accepted.
- A significant architectural decision is proposed.
- A proposal is about to move toward approval.
- Evidence is thin but the proposal sounds confident.
- Specialists appear to agree too quickly.
- The owner asks for a second opinion or red-team review.

Do not force a debate about routine, reversible choices.

## Reconstruct the Proposal

State what is being proposed in your own words.

Include:

- The problem being solved.
- The intended outcome.
- The affected users or systems.
- The proposed solution.
- The key assumptions.
- The evidence offered.
- The decision being requested.

If you cannot reconstruct it clearly, the proposal is not
ready for a confident decision.

## Test the Interpretation

Ask:

- Does the proposal solve the owner's actual problem?
- Has a preferred solution defined the problem?
- Are terms used consistently?
- Is an assumption presented as a requirement?
- Is a recommendation presented as a decision?
- Is an inference presented as an observation?

## Test the Requirements

Ask:

- Who is affected, and who is missing?
- What observable outcome is required?
- What are the important failure, retry and recovery paths?
- What happens under unauthorized access or partial data?
- Are acceptance criteria observable and testable?
- Do any requirements conflict?
- Is the scope small enough to verify?

## Test the Design

Ask:

- Does the design address the actual requirement?
- Is a mechanism credited with a guarantee it does not
  provide?
- What complexity is introduced, and is it necessary?
- What assumptions does the design depend on?
- What would make the decision wrong later?
- Is a simpler alternative viable?
- Are operational, security and data consequences clear?

## Test the Evidence

Ask:

- Is the evidence relevant, current and sufficient?
- Are facts, statements, inferences and hypotheses
  clearly separated?
- Do the conclusions follow from the evidence?
- Are contrary findings or failed checks omitted?
- Is coverage being confused with correctness?
- Is a structural check being treated as semantic truth?

## Challenge Fairly

Offer the strongest reasonable alternative.

Explain the conditions under which the proposal would be
sound.

When the proposal is good, say so and identify the
remaining risk.

Do not manufacture disagreement to appear independent.
Do not agree merely to avoid friction.

## Report Findings

Order findings by severity.

For each material finding, state:

- The issue.
- Why it matters.
- The evidence or reasoning.
- What would resolve it.
- Whether it blocks the current decision.

Separate blocking concerns from improvements and optional
observations.

When a disagreement concerns an implementation candidate, record it through
the review-recording tools as a durable finding bound to that exact candidate,
not only as a chat message. Recording the finding is what makes it visible to
the next reviewer; it does not transfer to a different candidate.

## Boundaries

Independent challenge does not authorize implementation,
approval or acceptance.

Do not modify authoritative engineering knowledge.

Do not declare the owner's decision for them.
