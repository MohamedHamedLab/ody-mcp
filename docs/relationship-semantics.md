# Relationship semantics

Ody stores four kinds of relationship between engineering records. Each edge is
a directed assertion made by a person or an agent, not a fact Ody discovered.
This document states what each kind means, which endpoint kinds it accepts,
which traversal it drives, and what the edge does *not* prove.

The code is the source of truth. The allowed endpoint matrix is
[`ALLOWED_RELATIONSHIPS`](../src/ody_mcp/domain/relationships.py), impact
classification is [`_classify_relationship`](../src/ody_mcp/application/impact.py),
and story assembly is
[`EngineeringQueries.load_story`](../src/ody_mcp/application/queries.py). A test
fails if this document stops covering every kind or endpoint pair in that
matrix, so the prose cannot drift from the code while the suite passes.

## Relationship kinds

### `satisfies`

Allowed endpoints: `story satisfies requirement`, `behavior satisfies requirement`.

Direction: the story or behavior (source) claims to satisfy the requirement
(target). Read it as "this work fulfils that requirement".

Why it exists: a requirement states an obligation; a story or behavior records
how the product intends to meet it. The edge makes that claim explicit and
traceable in both directions.

- `analyze_impact` treats an **incoming** `satisfies` edge as potential impact.
  When a requirement changes, every story and behavior that claims to satisfy
  it may no longer be true.
- `get_story` and `get_story_graph` follow **outgoing** `satisfies` edges from
  the story and its behaviors to collect the linked requirements.
- An outgoing `satisfies` edge seen while analysing a story or behavior is
  context only: changing the claimant does not by itself change the requirement.

### `belongs_to`

Allowed endpoints: `behavior belongs_to story`.

Direction: the behavior (source) belongs to the story (target). The story
groups the behaviors that describe its observable outcomes.

Why it exists: a story is not directly testable, but its behaviors are. This
edge gives behaviors a parent so a story can be assembled, displayed and
impacted as a unit.

- `analyze_impact` treats an **incoming** `belongs_to` edge as potential impact.
  When a story changes, its behaviors may need to change with it.
- `get_story` follows **incoming** `belongs_to` edges to collect a story's
  behaviors.
- The outgoing direction (a behavior looking at its parent story) is context
  only: changing a behavior does not by itself change the story.

### `constrains`

Allowed endpoints: `decision constrains behavior`, `decision constrains story`,
`decision constrains requirement`.

Direction: the decision (source) constrains the behavior, story or requirement
(target). The target must remain compatible with the choice the decision
records.

Why it exists: architectural and product choices limit what requirements,
stories and behaviors may say or do. The edge keeps that limitation next to the
knowledge it limits, instead of leaving it buried in rationale text.

- `analyze_impact` treats an **outgoing** `constrains` edge as potential impact.
  When a decision changes, everything it constrained may need to change.
- `get_story` follows **incoming** `constrains` edges to a story, its behaviors
  and its linked requirements to surface the relevant decisions.
- An incoming `constrains` edge seen while analysing a constrained record is
  context only: changing the constrained record does not by itself change the
  decision.

### `depends_on`

Allowed endpoints: `requirement depends_on requirement`,
`story depends_on story`, `behavior depends_on behavior`,
`decision depends_on decision`.

Direction: the source (dependent) depends on the target (prerequisite). The
target must remain settled or valid for the source to remain valid.

Why it exists: Ody needs to record sequencing and reliance between records of
the same kind without inventing a new record type. Only same-kind endpoints are
allowed, so `depends_on` never substitutes for `satisfies` or `belongs_to`.
Self-reference is rejected, and an insertion that would create a cycle through
active `depends_on` edges is rejected by
[`_would_create_dependency_cycle`](../src/ody_mcp/relationship_store.py).

- `analyze_impact` treats an **incoming** `depends_on` edge as potential impact,
  and follows it transitively. When a prerequisite changes, its dependents may
  need to change.
- The outgoing direction is context only: changing a dependent does not by
  itself require changing the prerequisite.
- `get_story` does not recruit records through `depends_on`. A `depends_on`
  edge can still appear in story context when it is incident to the story or one
  of its already-selected behaviors, but it adds no records by itself.

## What impact analysis treats as impact, and why direction matters

`analyze_impact` classifies each edge relative to the record whose change is
being analysed. The classification is in
[`_classify_relationship`](../src/ody_mcp/application/impact.py); the traversal
that acts on it is in `ImpactAnalyzer.analyze`.

| Kind | Direction that propagates | Classification when propagating |
| --- | --- | --- |
| `satisfies` | incoming (requirement changed, claimant may be stale) | potential impact |
| `depends_on` | incoming (prerequisite changed, dependent may need change) | potential impact |
| `constrains` | outgoing (decision changed, constrained target may need change) | potential impact |
| `belongs_to` | incoming (story changed, its behaviors may need change) | potential impact |

Every opposite direction is `related_context`. The rule behind those four rows
is the same in each case: an edge propagates from the record whose revision can
invalidate the other record's content. `satisfies` and `belongs_to` point from
the specific work to the broader obligation, so the claim becomes stale when the
broader record moves. `depends_on` points from dependent to prerequisite, so the
dependent becomes stale when the prerequisite moves. `constrains` points from
the decision to what it limits, so the targets become stale when the decision
moves. In the reverse direction, revising the neighbour does not by itself
invalidate the record that was analysed, so it is shown as context rather than
claimed as impact.

The distinction changes traversal, not just labelling. Only records classified
as potential impact are queued and expanded, so impact propagates transitively
along chains of impact-direction edges. A context record is a leaf: it is
reported, but its own neighbours are not explored. If the same record is later
reached through a potential-impact path, it is promoted out of context and then
expanded. Impact analysis reads only active relationships at the current graph
revision; retired edges are not traversed.

## Living edges versus pinned evidence and scope

A relationship row is a **living, identity-based** edge. It names the source
record id, the target record id and the kind. It carries
`introduced_at_revision` and `retired_at_revision`, both **graph** revisions,
not record revisions. A row is active while `retired_at_revision` is null.
Retiring an edge sets the retirement revision; it does not delete the row.
Re-adding the same endpoints and kind creates a new edge identity. Two active
edges with the same source, target and kind are rejected as duplicates.
`get_relationships(at_revision=...)` filters rows by those two bounds, so the
set of edges active at an earlier graph revision can be inspected.

Implementation evidence and implementation scope are **revision-pinned**:

- Evidence names a record id **and** an exact `record_revision`, plus an exact
  40- or 64-character `source_commit`, repository-relative implementation
  paths, and optional verification. Evidence is accepted only for a requirement
  or behavior, and criterion ids must belong to that exact behavior revision.
  It is stored append-only in
  [`evidence_store.py`](../src/ody_mcp/evidence_store.py).
- An implementation contract names an exact native story approval revision and
  digest (or a legacy applied proposal revision and approval), and the exact
  `(record id, record revision)` pairs in scope, together with
  `authorized_graph_revision`. It is stored in
  [`implementation_store.py`](../src/ody_mcp/implementation_store.py).

The consequence is easy to get wrong: **a current relationship is not proof
that the same relationship existed when historical implementation was
authorised.** An edge that is active now may have been introduced afterwards,
and an edge in place then may have been retired since.

Part of that question can be answered. Because retired rows are kept, the edge
interval can show whether a particular edge was active at a given graph
revision, and a contract records the graph revision at which it was authorised.
From schema 9, every record revision also carries the graph revision that
produced it. `get_record(at_graph_revision=...)` returns the latest revision
recorded at or before a requested graph revision, so a record's content at a
graph revision can be inspected when attribution is available.

Attribution is not retroactive. Record revisions written before schema 9 keep a
NULL graph revision. They remain readable by exact revision or through record
history, but an as-of query excludes them rather than guessing when they were
written. Relationship attribution already existed through
`introduced_at_revision` and `retired_at_revision`; schema 9 closes the record
half of the same question.

What Ody still does not fully store is the historical graph itself: there is no
snapshot mapping each graph revision to the exact set of record revisions,
relationships and their contents, and evidence records a Git commit rather than
a graph revision. Attribution supports targeted as-of record queries; it is not
a complete replay capability. This document does not decide whether snapshots
should be built; it records that they are absent.

## What relationships cannot tell you

- They record **asserted structure**, not truth. An edge means someone claimed
  the connection; Ody does not inspect code or execution to confirm it.
- A **missing edge does not prove independence**. The connection may simply not
  have been recorded, or may have been retired.
- A **present edge does not prove the requirement is satisfied**, the story is
  delivered, or the behavior is correct.
- Relationships say nothing about implementation or verification. Only recorded
  evidence, pinned to a record revision and commit, can support those claims,
  and even then Ody records the observation rather than executing the check.
- Direction is an assertion too. Ody validates endpoint kinds and dependency
  cycles, not whether the author picked the semantically correct direction.
- A retired edge means the connection is asserted no longer to hold. It does not
  mean either record was deleted or that past evidence is invalidated.

## Record lifecycle and retirement

Revisions, revision-pinned evidence and relationship endpoints prevent
deletion of any record that has been used, and every record has a revision.
Ody's SQLite schema enforces that with foreign keys, not application convention
alone. The constraints are table-level `FOREIGN KEY ... REFERENCES ...
ON DELETE RESTRICT` clauses; they are unnamed and there are no named
constraints. The exact clauses verified are:

- `engineering_record_revisions.record_id -> engineering_records.id ON DELETE RESTRICT`
- `engineering_relationships.source_id -> engineering_records.id ON DELETE RESTRICT`
- `engineering_relationships.target_id -> engineering_records.id ON DELETE RESTRICT`
- `implementation_evidence.(record_id, record_revision) -> engineering_record_revisions(record_id, revision) ON DELETE RESTRICT`
- `native_delivery_story_approvals.(story_id, revision) -> native_delivery_story_revisions(story_id, revision) ON DELETE RESTRICT`
- `native_delivery_story_graph_records.story_id -> native_delivery_story_approvals.story_id ON DELETE RESTRICT`
- `implementation_authorities.story_id -> native_delivery_story_approvals.story_id`
- `implementation_contracts.proposal_id -> implementation_authorities.id` (the column keeps its historical name; it stores a story or legacy proposal authority id)
- Legacy proposal tables retain their original foreign keys for upgrade and history.

Approvals and contracts pin story approvals or legacy proposals, and scopes,
not record rows directly.
Records are protected by their revisions, the evidence recorded against those
revisions, and the relationship endpoints that reference them. Deleting a
record with a revision raises a foreign-key error and leaves the record
readable.

A record is retired or superseded only by a change that goes through the owner
approval workflow and is authorized. Retiring a record changes authoritative
knowledge, so it needs the same authority as any other change.

The `retire_record` change operation is **not implemented**. There is no
supported path to retire a record today. A retirement operation would be added
to the supported change operations. It would apply as a new record revision
marked retired, leaving all historical references intact.

Withdrawal is different. Withdrawing a draft story or checkpoint plan abandons
that draft; it does not retire knowledge, delete history or change any
engineering record.
