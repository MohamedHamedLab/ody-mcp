# Ody tool inventory: 42 tools

Ody exposes a fixed surface of MCP tools over local stdio; this document lists each one with its purpose, whether it reads or writes, the operating profiles that expose it, and its principal failure.

A profile name below is the profile that actually exposes the tool. Reader tools appear in every profile. Drafter-only additions appear in drafter and full, implementer-only additions in implementer and full, and reviewer-only additions in reviewer and full.

## Knowledge and impact (12)

- `get_project_summary` — Retrieve persistent project identity, schema version, current graph revision and capability flags. It reads and never writes, and it is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is PROJECT_NOT_FOUND when the database has not been initialized, or SCHEMA_METADATA_INVALID when the project identity or graph metadata is unreadable.

- `get_engineering_handoff` — Recover the engineering context a fresh session needs in one read-only call: project identity, bounded approved context, the selected contract with freshness and validation, the active checkpoint, the candidate, derived verification, reviews, blockers and available actions. It reads and never writes, and it is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 17 or PROJECT_NOT_FOUND when project identity or graph metadata is missing; when no contract is authorized it returns an honest bundle rather than raising.

- `get_record` — Retrieve one engineering record by stable identity, optionally at an exact revision or as of a graph revision. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when both a revision and a graph revision are supplied.

- `list_records` — Browse current engineering records, optionally filtered by requirement, story, behavior or decision, with pagination. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the limit is outside 1 to 100 or the offset is negative.

- `search_records` — Search current record content using Unicode-aware case-insensitive substring matching rather than semantic ranking. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT for an empty query or an out-of-range limit or offset.

- `get_record_history` — Retrieve all recorded revisions of one engineering record in ascending revision order. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record.

- `get_record_provenance` — Trace an exact record revision back to the applied proposal and approval that produced it, when one exists. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or PROPOSAL_INTEGRITY_ERROR when stored approval or revision data does not match the record's origin.

- `get_relationships` — Retrieve incoming and outgoing relationships, currently active or as they existed at a graph revision. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record; an empty result does not prove that no relationship exists.

- `get_story` — Retrieve a user story with its specified behaviors, linked requirements, relevant decisions and relationships. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when the record is not a user story.

- `get_story_graph` — Return a Mermaid story graph with verification status derived for a specified commit from recorded evidence. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown story, COMMIT_NOT_FOUND when the requested commit does not resolve, or GIT_UNAVAILABLE when Git cannot be inspected.

- `analyze_impact` — Identify potentially affected records from recorded relationships and dependency rules, with paths and deterministic prioritisation. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is RECORD_NOT_FOUND for an unknown record, or INVALID_ARGUMENT when depth is outside 1 to 10 or the record cap is outside 1 to 500.

- `get_traceability_report` — Report project-wide structural graph errors separately from advisory traceability gaps in one read-only snapshot. It reads only and is exposed by reader, drafter, implementer, reviewer and full. It fails rather than returning a partial or clean report when the graph revision metadata is missing, and an empty report does not prove completeness.

## Proposals (8)

- `draft_change` — Record revision 1 of a draft change proposal describing intended operations, open questions and optional provenance, without applying anything. It writes a proposal record but leaves engineering knowledge and the graph revision unchanged, and it is exposed by drafter and full. Its principal failure is PROPOSAL_STALE when the expected graph revision no longer matches, REQUEST_CONFLICT when a request id is reused, or INVALID_ARGUMENT for invalid operations.

- `revise_proposal` — Append a new immutable revision to an existing draft proposal. It writes a revision but leaves engineering knowledge and the graph revision unchanged, and it is exposed by drafter and full. Its principal failure is PROPOSAL_NOT_DRAFT when the proposal is no longer a draft, PROPOSAL_STALE when the graph has moved, or REVISION_CONFLICT when the proposal revision changed concurrently.

- `get_proposal` — Retrieve one proposal revision with its digest, base graph revision, current flag and any recorded approval. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is PROPOSAL_NOT_FOUND for an unknown proposal, and a draft it returns is not agreed engineering knowledge.

- `list_proposals` — Browse change proposals, optionally filtered by status and paginated deterministically. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is INVALID_ARGUMENT when the limit is outside 1 to 100 or the offset is negative.

- `get_proposal_history` — Retrieve the revision history of a proposal in ascending revision order with the current flag. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is PROPOSAL_NOT_FOUND for an unknown proposal.

- `compare_proposal_revisions` — Compare two saved revisions of one proposal by metadata, operation targets and open question identifiers. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is PROPOSAL_NOT_FOUND for an unknown proposal, or INVALID_ARGUMENT when a requested revision is below 1.

- `validate_proposal` — Validate one exact proposal revision against the current graph without modifying anything, reporting structural, stale and integrity issues, blocking questions and approval eligibility. This is a write-side validation: it runs inside a BEGIN IMMEDIATE transaction that is always rolled back, so it is exposed by drafter and full and is absent from reader. Its principal failure is PROPOSAL_NOT_FOUND for an unknown proposal or PROPOSAL_STALE when the revision no longer applies, while ineligibility and the first failing operation are reported in the result rather than raised one by one.

- `withdraw_proposal` — Abandon a draft proposal, recording who withdrew it, when and an optional reason, without withdrawing engineering knowledge. It writes the proposal lifecycle state only and is exposed by drafter and full. Its principal failure is INVALID_ARGUMENT when the attributor or reason is blank, or PROPOSAL_NOT_DRAFT when the proposal is already applied or no longer a draft.

## Implementation evidence (2)

- `record_implementation_evidence` — Append confirmed source and verification references for an exact engineering record revision and Git commit. It writes an evidence row and is exposed by implementer and full. Its principal failure is EVIDENCE_INVALID when the referenced revision or evidence shape is unusable, and the write is refused unless confirmed=true is supplied explicitly.

- `list_implementation_evidence` — List recorded evidence for the current or a specified record revision and optional Git commit, with pagination. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 6, or an error when the referenced record revision does not exist.

## Implementation contracts (6)

- `get_implementation_contract` — Read an owner-authorized implementation scope with its derived freshness, verification status and linked verification for a commit. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is CONTRACT_STALE when the contract or requested revision is unknown or unusable, including a draft revision that does not authorize work.

- `get_implementation_contract_history` — List every revision of an implementation contract in order with state, digest, attribution and current flag. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 12, or CONTRACT_STALE when the contract does not exist.

- `list_implementation_contracts` — List the contract documents saved for an applied proposal, regardless of revision state. It reads only and is exposed by reader, drafter, implementer, reviewer and full. Its principal failure is SCHEMA_UPGRADE_REQUIRED below schema 7; an empty list does not mean the proposal has no history.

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
