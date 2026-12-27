# Ody tool inventory: 40 tools

Ody exposes a fixed surface of MCP tools over local stdio; this document lists each one with its purpose, whether it reads or writes, the operating profiles that expose it, and its principal failure.

A profile name below is the profile that actually exposes the tool. Reader tools appear in reader, drafter, implementer, reviewer and full. Drafter-only additions appear in drafter and full, implementer-only additions in implementer and full, and reviewer-only additions in reviewer and full. The lean `workflow` profile exposes 16 tools for day-to-day Standard and Strict agent workflows: `get_project_summary`, `get_engineering_handoff`, `get_markdown_delivery`, `get_story_build_readiness`, `get_delivery_story`, `get_implementation_contract`, `get_implementation_checkpoint`, `search_records`, `analyze_impact`, `check_implementation_scope`, `save_delivery_story`, `start_implementation_checkpoint`, `complete_implementation_checkpoint`, `verify_checkpoint`, `record_checkpoint_review`, and `get_acceptance_readiness`.

## Knowledge and impact (13)

- `get_project_summary` — Retrieve persistent project identity, schema version, current graph revision and capability flags. It reads and never writes, and it is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is PROJECT_NOT_FOUND when the database has not been initialized, or SCHEMA_METADATA_INVALID when the project identity or graph metadata is unreadable.

- `get_markdown_delivery` — Read project delivery progress, stories and checkpoint results from Markdown, optionally filtered by milestone. Available in all profiles.
- `get_engineering_handoff` — Recover the engineering context a fresh session needs in one read-only call: project identity, bounded approved context, the selected contract with freshness and validation, the active checkpoint, the candidate, derived verification, reviews, blockers and available actions. It reads and never writes, and it is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 17 or PROJECT_NOT_FOUND when project identity or graph metadata is missing; when no contract is authorized it returns an honest bundle rather than raising.

- `get_record` — Retrieve one engineering record by stable identity, optionally at an exact revision or as of a graph revision. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when both a revision and a graph revision are supplied.

- `list_records` — Browse current engineering records, optionally filtered by requirement, story, behavior or decision, with pagination. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the limit is outside 1 to 100 or the offset is negative.

- `search_records` — Search current record content using Unicode-aware case-insensitive substring matching rather than semantic ranking. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT for an empty query or an out-of-range limit or offset.

- `get_record_history` — Retrieve all recorded revisions of one engineering record in ascending revision order. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record.

- `get_record_provenance` — Trace an exact record revision back to the native story revision and approval that produced it, or to a legacy applied proposal when one exists. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or PROPOSAL_INTEGRITY_ERROR when stored approval or revision data does not match the record's origin.

- `get_relationships` — Retrieve incoming and outgoing relationships, currently active or as they existed at a graph revision. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record; an empty result does not prove that no relationship exists.

- `get_story` — Retrieve a user story with its specified behaviors, linked requirements, relevant decisions and relationships. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when the record is not a user story.

- `get_story_graph` — Return a Mermaid story graph with verification status derived for a specified commit from recorded evidence. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown story, COMMIT_NOT_FOUND when the requested commit does not resolve, or GIT_UNAVAILABLE when Git cannot be inspected.

- `analyze_impact` — Identify potentially affected records from recorded relationships and dependency rules, with paths and deterministic prioritisation. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when depth is outside 1 to 10 or the record cap is outside 1 to 500.

- `get_traceability_report` — Report project-wide structural graph errors separately from advisory traceability gaps in one read-only snapshot. It reads only and is exposed by reader, drafter, implementer, reviewer and full. It fails rather than returning a partial or clean report when the graph revision metadata is missing, and an empty report does not prove completeness.

## Story delivery (2)

- `save_delivery_story` — Save a draft story with scope, an end-to-end check,
  and ordered checkpoint outlines. Pass the story ID and expected revision to
  update that draft. Exposed by drafter and full. Approval is owner CLI only.
- `get_delivery_story` — Read a story and the recorded status, scope, and
  criteria for its checkpoints. Exposed by reader, drafter, implementer, reviewer and full.

- `get_story_build_readiness` — Compute dependency order, stable plan digests, and build readiness for a Markdown delivery story or feature. It reads only and is exposed by reader, drafter, implementer, reviewer, workflow and full. Its principal failure is INVALID_ARGUMENT when the story or feature target is missing or ambiguous.

- `verify_checkpoint` — Execute configured check commands directly from `.ody.toml` (without a shell), capture exit codes and SHA-256 output digests, run scope checks, optionally register a candidate and record verification evidence for native contracts, and atomically update Markdown `## Result` fields. Exposed by implementer, workflow and full. Its principal failure is INVALID_ARGUMENT for an unresolvable commit, unknown check name, or invalid `.ody.toml`.

- `record_checkpoint_review` — Record an implementation review, append all findings, and return updated acceptance readiness in one call. Exposed by reviewer, workflow and full. Its principal failure is INVALID_ARGUMENT when the candidate is missing or a review/finding field is invalid; recording a review is not owner acceptance.

## Implementation evidence (2)

- `record_implementation_evidence` — Append confirmed source and verification references for an exact engineering record revision and Git commit. It writes an evidence row and is exposed by implementer and full. Its principal failure is EVIDENCE_INVALID when the referenced revision or evidence shape is unusable, and the write is refused unless confirmed=true is supplied explicitly.

- `list_implementation_evidence` — List recorded evidence for the current or a specified record revision and optional Git commit, with pagination. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 6, or an error when the referenced record revision does not exist.

## Implementation contracts (6)

- `get_implementation_contract` — Read an owner-authorized implementation scope with its derived freshness, verification status and linked verification for a commit. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is CONTRACT_STALE when the contract or requested revision is unknown or unusable, including a draft revision that does not authorize work.

- `get_implementation_contract_history` — List every revision of an implementation contract in order with state, digest, attribution and current flag. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 12, or CONTRACT_STALE when the contract does not exist.

- `list_implementation_contracts` — List the contract documents saved for a native story approval (or a legacy applied proposal), regardless of revision state. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 7; an empty list does not mean the story has no history.

- `validate_implementation_contract` — Validate one contract revision without modifying anything, checking existence, decoding, state, approval lineage, scoped revisions, behavior presence, constraining decisions, criterion membership and scope completeness. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is CONTRACT_STALE when the revision is missing or unusable, while blockers make the result ineligible rather than raising, and eligible means no known blocker rather than verified safety.

- `revise_implementation_contract` — Stage the next revision of an implementation contract as a draft scope change for later owner authorization. It writes a draft revision but does not authorize work, and it is exposed by implementer and full as the implementation plan and scope staging tool. Its principal failure is CONTRACT_STALE when the expected revision is not current or a previous draft still awaits authorization, or INVALID_ARGUMENT for an invalid scope.

- `check_implementation_scope` — Compare observed changed paths with an authorized contract's allowed and prohibited paths for the working tree or a candidate commit. It reads only and is exposed by reader, drafter, implementer, reviewer and full. It does not raise for an out-of-scope edit and does not prevent one; an unknown repository, missing baseline or unresolvable candidate returns checked=false with an honest reason, so a clean result is not proven safety.

## Implementation candidates (2)

- `register_implementation_candidate` — Register one immutable commit under one exact authorized contract revision and record the scope verdict computed at that commit. It writes an append-only candidate row and is exposed by implementer and full. Its principal failure is COMMIT_NOT_FOUND when the commit does not resolve, INVALID_ARGUMENT for a mutable reference or invalid author, or CONTRACT_STALE when the revision is not authorized; a candidate with scope violations is recorded, not refused.

- `get_implementation_candidate` — Read one immutable implementation candidate and verify its digest. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the candidate does not exist, and reading never changes the candidate or the graph revision.

## Implementation reviews (5)

- `record_implementation_review` — Record one review bound to an exact implementation candidate and its contract revision. It writes a review row and is exposed by reviewer and full. Its principal failure is INVALID_ARGUMENT when the review type, reviewer or candidate is invalid or missing; recording a review does not authorize acceptance or implementation.

- `record_review_finding` — Append one finding to a review, assigning the next sequence number. It writes an append-only finding and is exposed by reviewer and full. Its principal failure is INVALID_ARGUMENT when the review is missing or a field or evidence reference is invalid, and a blocking finding still open blocks acceptance readiness.

- `update_review_finding` — Move one finding through its lifecycle with attribution: propose or withdraw a resolution, resolve, accept risk or mark not applicable. It writes a lifecycle change and is exposed by reviewer and full. Its principal failure is INVALID_ARGUMENT on an invalid transition or unknown finding, including a blocking finding that the raiser or resolver attempts to close under the cooperative self-close rule.

- `get_implementation_review` — Read one review with its findings in sequence order. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the review does not exist; a review is not owner acceptance.

- `list_review_findings` — List one candidate's findings, optionally filtered by status, in deterministic order. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT for an unknown candidate or an unrecognized status filter.

## Acceptance readiness (1)

- `get_acceptance_readiness` — Report whether a candidate has any known acceptance blocker, derived from verification, findings and accepted risks. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the candidate does not exist; ready means no known blocker, not that the code is correct or accepted.

## Implementation checkpoints (6)

- `start_implementation_checkpoint` — Start a proposed checkpoint carrying a structured plan for the owner to approve. It writes a checkpoint row and is exposed by implementer and full. Its principal failure is CONTRACT_STALE when the revision is not authorized, revoked or missing a captured baseline, or INVALID_ARGUMENT for a plan violation or a second non-terminal checkpoint on the same revision.

- `record_implementation_checkpoint_update` — Append one lifecycle event and perform its status transition atomically. It writes an append-only event and is exposed by implementer and full. Its principal failure is INVALID_ARGUMENT when the checkpoint is still proposed, already completed or missing, or when the event kind is invalid.

- `attach_implementation_candidate` — Attach a candidate that belongs to the checkpoint's contract revision and move an in-progress checkpoint to candidate ready. It writes the attachment and one event and is exposed by implementer and full. Its principal failure is INVALID_ARGUMENT when the candidate belongs to a different contract or revision, or when the checkpoint is missing or in the wrong state.

- `complete_implementation_checkpoint` — Record that the implementer finished the unit of work, with a required summary. It writes the completion and a final note event and is exposed by implementer and full. Its principal failure is INVALID_ARGUMENT for an empty summary or a second completion; completion is not acceptance.

- `get_implementation_checkpoint` — Read one checkpoint with its ordered, append-only events. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the checkpoint does not exist.

- `list_implementation_checkpoints` — List checkpoints for a contract, optionally filtered by status. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT for an unknown contract or an unrecognized status filter; an empty list does not prove no work started.

### Markdown delivery pilot

The board’s **Delivery files** tab and `get_markdown_delivery` read the same
project Markdown. Start with `delivery/PROGRESS.md`, then store each story in
`delivery/<milestone>/<story>/STORY.md` and its numbered checkpoint files beside
it. Each story and checkpoint starts with a title and a bold **Status** line.
The handoff includes the saved **Result** section when present.

For a trial, point the board and MCP server at a disposable Ody state initialized
for the consumer checkout. Use the reader profile for handoff. The
`.opencode/commands/ody/resume.md` command provides an opt-in OpenCode entry
point. It can coexist with the consumer project’s `/delivery/` commands.
Markdown statuses are displayed as recorded in the files. Native story
approval, checkpoint approval, implementation and acceptance remain separate
owner decisions.

## MCP Annotations, Resources, and Prompts

Every registered tool declares MCP `ToolAnnotations` derived from `profiles.py`:

| Tool group | `readOnlyHint` | `destructiveHint` | `idempotentHint` | `openWorldHint` |
| --- | --- | --- | --- | --- |
| Read-only (`READER_TOOLS` and `validate_proposal`) | `true` | `false` | `true` | `false` |
| `verify_checkpoint` (async `.ody.toml` runner) | `false` | `false` | `false` | `true` |
| Legacy `withdraw_proposal` | `false` | `true` | `true` | `false` |
| All other write tools | `false` | `false` | `false` | `false` |

Read-only MCP Resources (`application/json`):

- `ody://project/summary` — persistent project identity, schema version, graph revision, and active profile.
- `ody://engineering/handoff` — bounded session recovery bundle (reports gracefully below schema 17).
- `ody://delivery/overview` — saved Markdown delivery records and feature maps.

Reusable MCP Prompts:

| Prompt | Purpose |
| --- | --- |
| `ody_resume` | Concise live snapshot (**Built**, **Stopped at**, **Next**). |
| `ody_plan` | One lean story plan with minimal checkpoints and updated `FEATURE-MAP.json`. |
| `ody_build` | Build, verify with `verify_checkpoint`, silently review, and sync in one shot. |
| `ody_review` | Fresh-context review against diff, scope, and trusted check evidence. |
