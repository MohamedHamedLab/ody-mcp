---
name: engineering-proposals
description: Prepare, revise and validate versioned engineering change proposals
  through the Ody MCP contracts while preserving human approval authority.
---

# Engineering Proposals

## Purpose

Preserve meaningful engineering intent, rationale,
decisions and unresolved questions in a versioned proposal
without treating the proposal as agreed knowledge.

The lifecycle is:

```text
retrieve knowledge -> draft -> review -> validate -> proposal brief -> human approval -> apply
```

Only the human approval command applies a proposal.

## When to Use

Use this skill when:

- A product or engineering change should be recorded.
- An existing draft needs a new revision.
- A proposal needs impact analysis before drafting.
- A proposal is being prepared for human approval.
- A previous proposal may be stale.

Do not create a proposal for every exploratory
conversation, question or hypothetical alternative.

## Before Drafting

Retrieve the relevant engineering knowledge:

- `get_project_summary` for identity, schema version and
  current `graph_revision`.
- `get_record`, `list_records`, `search_records`,
  `get_record_history`, `get_relationships` and `get_story`
  as needed.
- `analyze_impact` when relationships may be affected.
- `list_proposals(status="draft")` to avoid duplicate work.
- `get_proposal` and `get_proposal_history` when continuing
  existing work.

Use the graph revision associated with the knowledge that
informed the proposal.

Never invent a graph revision or silently rebase a
proposal onto newer knowledge.

## Record Shapes

Every record has:

- `id`: stable UUID.
- `revision`: positive integer.
- `title`: non-empty text.
- `kind`: `requirement`, `story`, `behavior` or `decision`.

Requirement:

```json
{
  "id": "<uuid>",
  "revision": 1,
  "title": "Brief title",
  "kind": "requirement",
  "requirement_kind": "functional",
  "statement": "The product must ...",
  "rationale": "Why this matters, or null."
}
```

`requirement_kind` is `functional`, `business_rule`,
`quality_attribute` or `constraint`.

User story:

```json
{
  "id": "<uuid>",
  "revision": 1,
  "title": "Brief title",
  "kind": "story",
  "actor": "Who benefits",
  "need": "What they need",
  "benefit": "Why it matters"
}
```

Behavior:

```json
{
  "id": "<uuid>",
  "revision": 1,
  "title": "Brief title",
  "kind": "behavior",
  "statement": "Observable behavior.",
  "acceptance_criteria": [
    { "id": "<uuid>", "statement": "Observable condition." }
  ]
}
```

A behavior needs at least one acceptance criterion. Criterion
IDs must be unique.

Criterion identity is the id, not the statement. When revising a behavior, an
unchanged id and statement may keep prior evidence; the same id with a changed
statement is a new meaning and inherits none; a new id never inherits. Reuse ids
deliberately.

Decision:

```json
{
  "id": "<uuid>",
  "revision": 1,
  "title": "Brief title",
  "kind": "decision",
  "question": "The decision question",
  "options": [
    { "id": "<uuid>", "description": "Option A" },
    { "id": "<uuid>", "description": "Option B" }
  ],
  "selected_option_id": "<uuid>",
  "rationale": "Why this option was selected."
}
```

Option IDs must be unique and `selected_option_id` must
exist in `options`.

## Operations

`draft_change` and `revise_proposal` accept a tuple of
operations.

Create a record:

```json
{
  "operation": "create_record",
  "record": { "...": "record with revision 1" }
}
```

Revise a record:

```json
{
  "operation": "revise_record",
  "expected_revision": 2,
  "record": { "...": "same id, revision 3" }
}
```

The new record revision must equal `expected_revision + 1`.
A record may only be changed once per proposal revision.

Add a relationship:

```json
{
  "operation": "add_relationship",
  "relationship": {
    "id": "<uuid>",
    "source": { "id": "<uuid>", "kind": "story" },
    "target": { "id": "<uuid>", "kind": "requirement" },
    "kind": "satisfies"
  }
}
```

Retire a relationship:

```json
{
  "operation": "retire_relationship",
  "relationship_id": "<uuid>"
}
```

A relationship may only be changed once per proposal
revision.

Allowed relationship pairs:

| Kind | Source | Target |
| --- | --- | --- |
| `satisfies` | story, behavior | requirement |
| `belongs_to` | behavior | story |
| `constrains` | decision | behavior, story, requirement |
| `depends_on` | requirement, story, behavior, decision | same kind |

Self-referencing relationships are invalid.

## Open Questions

Represent unresolved questions explicitly:

```json
{
  "id": "<uuid>",
  "question": "What remains undecided?",
  "blocking": true
}
```

Blocking questions make a proposal ineligible for approval.
Do not hide or remove them to make validation pass.

## Drafting

For nested operations, write a JSON document to `.ody/proposals/<name>.json`
and pass that project-relative path as `operations_file`. Include the
`operations` array and any `open_questions` and `provenance` in the file.
Title, summary, rationale and expected revisions still come from the call.

Use optional `provenance` when the original intention, explicit decisions
or sources explain why the change is proposed. Copy relevant owner wording
verbatim into `original_owner_intent`. Include only confirmed owner
decisions in `owner_decisions` and identify relevant notes, documents or
earlier records in `source_references`. These fields are submitted for
the owner's review and included in the revision digest.

Ody parses and validates the file before saving a draft. If the file is
rejected, correct its JSON or domain fields before retrying. Keep the source
file local and use the stored proposal and digest for review and approval.

Call:

```text
draft_change(
  title,
  summary,
  rationale,
  operations,
  expected_graph_revision,
  open_questions=()
)
```

This creates revision 1 as a draft. It does not apply
anything, advance the graph or authorize implementation.

A draft is not agreed engineering knowledge.

A draft proposal, including an experimental Business
Understanding proposal, is not a product requirement.
Treat it as proposed intent until it is approved and
applied.

## Revising

Call:

```text
revise_proposal(
  proposal_id,
  expected_proposal_revision,
  expected_graph_revision,
  title,
  summary,
  rationale,
  operations,
  open_questions=()
)
```

Only draft proposals may be revised. Previous revisions stay
immutable.

Retrieve the current proposal and relevant knowledge before
revising.

When using `operations_file`, include the complete revised operation list
and any unresolved questions. Preserve stable IDs from the current draft.

Omit `provenance` to carry it forward. When explicitly changing it, submit
the complete replacement and preserve original wording that still applies.
Use `compare_proposal_revisions` when the owner needs to see what changed
between two saved revisions.

A newer graph revision alone does not invalidate a draft. Staleness is scoped
to the records and relationships the revision touches, and to decisions that
actively constrain them. Review those changes; treat unrelated graph activity
as context.

Do not automatically retry a stale write with the latest
revision.

## Authorizing implementation

For implementation of an applied proposal, show the owner the intended scope
and the human-only authorisation command from the README. Repeat `--record
<id>` to select only the approved requirements or behaviors being handed off.
The owner runs it and confirms the scope. Retrieve the resulting contract
before delegating code changes, and pass its ID and pinned scope to the
implementation and verification roles.

## Validating

Call:

```text
validate_proposal(proposal_id, revision)
```

Validation reports:

- `structurally_applicable`
- `stale`
- `engineering_integrity_ok`
- `eligible_for_approval`
- `blocking_questions`
- `issues`

Validate the exact revision being recommended.

Validation establishes technical applicability and approval
eligibility. It does not establish semantic correctness,
human agreement or authorization.

A structurally valid proposal can still describe the wrong
product.

## Human Approval

If validation succeeds and no blocking questions remain, render the exact
revision as a `proposal-brief` for the owner to read before deciding. Give the
owner the human-only approval command and revision from the README.

Approval binds to the stored revision digest, not to the brief. `--file` only
refuses a stale brief; the recorded approval still applies to the exact
revision and digest the owner previewed.

Agents must not:

- Run the approval command.
- Simulate interactive confirmation.
- Modify the engineering database directly.
- Treat discussion, interest or validation as approval.
- Claim a proposal was applied without retrieving it and
  confirming its recorded status and approval.

## After Approval

Retrieve the proposal and relevant engineering knowledge to
confirm:

- The proposal status is applied.
- The approval refers to the exact revision.
- The expected records and relationships now exist.
- The graph revision advanced.

Approval of engineering knowledge does not by itself
authorize source-code implementation.

## Communication

Explain proposals in terms of:

- Engineering intent.
- Customer or business outcome.
- Affected knowledge.
- Architectural consequences.
- Meaningful trade-offs.
- Unresolved questions.

Do not expose internal identifiers unless they help the
human perform the current task.
