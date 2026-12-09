---
name: impact-analysis
description: Investigate which recorded requirements, stories, behaviors,
  decisions and relationships may be affected by a proposed engineering change.
---

# Impact Analysis

## Purpose

Identify the engineering knowledge that may be affected
by a change before the change is formalized or applied.

Impact analysis supports judgment. It does not prove that
every dependency has been recorded or that implementation
changes are necessary.

## When to Use

Use this skill when:

- A requirement, behavior, story or decision may change.
- A new capability may overlap existing knowledge.
- A draft story or checkpoint plan needs an explicit impact assessment.
- The owner asks what else a change could affect.
- Implementation revealed a conflict with recorded knowledge.

Do not use it as a mandatory step for a local change with
no plausible engineering-knowledge impact.

## Establish the Change

Describe the proposed change precisely:

- What is being added, revised, retired or clarified.
- Which existing records are directly affected.
- Whether the change is product, behavior, architecture
  or implementation scope.
- Whether the owner has authorized only investigation.

Do not analyze against an assumed change. If the change
is ambiguous, state the interpretation being used.

## Retrieve the Current Knowledge

Use the Ody MCP read tools within their actual contracts.

Start with `get_project_summary` to obtain the current
engineering graph revision.

Use:

- `get_record(record_id, revision=None)` for one record.
- `get_record_history(record_id)` for revision context.
- `list_records(kind=None, limit=20, offset=0)` to browse.
- `search_records(query, kind=None, limit=20, offset=0)` for
  candidate records. Search is substring matching, not
  semantic ranking, and an empty result proves nothing.
- `get_relationships(record_id, at_revision=None)` for
  incoming and outgoing edges.
- `get_story(story_id)` for a story's linked requirements,
  behaviors, decisions and relationships.
- `analyze_impact(record_id, max_depth=5, max_records=100)`
  for recorded dependency paths.

Treat records as the current agreed understanding, not as
proof of implementation or verification.

## Interpret the Graph

Use relationships according to their recorded meaning:

- `satisfies`: a story or behavior fulfills a requirement.
- `belongs_to`: a behavior belongs to a story.
- `constrains`: a decision constrains a behavior, story or
  requirement.
- `depends_on`: a record depends on another record of the
  same kind.

Relationship direction matters.

A recorded edge is evidence of a stated relationship, not
proof of a runtime dependency.

A missing edge may mean there is no dependency, or that the
dependency was never recorded. State which interpretation
the evidence supports.

Impact is computed over recorded relationships only. The absence of an edge is
not evidence of independence; it is a gap in what has been recorded.

## Investigate Beyond the Graph

When recorded knowledge is insufficient, inspect relevant
source code, tests and documentation with read-only tools.

Look for:

- Behavior that mentions the affected record.
- Tests that encode the current expectation.
- Configuration or contracts that depend on the behavior.
- Related delivery stories that are still drafts.
- Historical revisions that explain the current shape.

Do not treat an empty engineering graph as proof that no
requirements or implementation exist.

## Assess Impact

Classify each affected item:

- Directly changed.
- Likely affected through a recorded relationship.
- Potentially affected through implementation coupling.
- Unaffected but related context.
- Unknown due to missing evidence.

Result caps prioritise directly affected records over surrounding context.
When a result is truncated, report the truncation and what was omitted; never
present a capped list as complete.

For each material item, explain:

- Why it may be affected.
- The evidence or path supporting that conclusion.
- Whether the impact is structural, behavioral or
  implementation-level.
- What remains uncertain.

## Check Revision and Staleness

Record the graph revision used for the analysis.

A story or plan based on an older graph may be stale. Do not
silently rebase it.

If the graph changed:

1. Retrieve the current relevant records.
2. Identify what changed.
3. Reconsider affected assumptions.
4. Report whether the earlier analysis still holds.

## Report

Provide:

- The change analyzed.
- The graph revision used.
- Directly affected records.
- Potentially affected records and paths.
- Items requiring human or specialist judgment.
- Gaps in recorded knowledge.
- Recommended next investigation.

Do not present potential impact as a confirmed
implementation requirement.

## Boundaries

Impact analysis is read-only.

Do not draft, revise, approve or apply a delivery story
or checkpoint as part of this skill.

Do not modify engineering knowledge or source code.
