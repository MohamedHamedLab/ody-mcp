# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project

`ody-mcp` — a Model Context Protocol (MCP) server that maintains persistent
engineering knowledge (requirements, user stories, behaviors, architectural
decisions), analyses the impact of changes, and manages versioned engineering
change proposals. Human approval is performed through an interactive CLI
command; agents can draft and validate proposals but are not permitted to
approve them.
Python 3.12+, packaged with `uv` and the `uv_build` backend.

## Commands

```bash
uv sync                # install dependencies (incl. dev group)
uv run pytest          # run tests
uv run ruff check .    # lint
uv run ruff format .   # format
uv run ody-mcp --help  # list CLI subcommands
uv run ody-mcp init --project <dir> --state <db> [--name <name>]
uv run ody-mcp migrate --state <db>                 # explicit schema upgrade
uv run ody-mcp status --state <db>
uv run ody-mcp serve --project <dir> --state <db>   # stdio; needs an MCP client
uv run ody-mcp approve --state <db> --proposal <uuid> --revision <n> [--approver <name>]
                                                    # interactive; human-only
uv run ody-mcp authorize-implementation --state <db> --proposal <uuid> --revision <n>
                                                    # interactive; human-only
uv run ody-mcp revoke-implementation --state <db> --contract <uuid> --revision <n> --reason <text>
                                                    # interactive; human-only
uv run ody-mcp approve-checkpoint --state <db> --checkpoint <uuid>
                                                    # interactive; human-only
uv run ody-mcp withdraw-checkpoint --state <db> --checkpoint <uuid> --reason <text>
                                                    # interactive; human-only
uv run ody-mcp accept-implementation --state <db> --candidate <uuid>
                                                    # interactive; human-only
uv run ody-mcp handoff --state <db> [--contract <uuid>]        # read-only; prints JSON
uv run ody-mcp story-graph --state <db> --story <uuid> [--source-commit <sha>]
                                                    # read-only; prints Mermaid
uv run ody-mcp brief --state <db> --checkpoint <uuid> [--out <path>]
uv run ody-mcp report --state <db> --checkpoint <uuid> [--out <path>]
uv run ody-mcp status-report --state <db> [--out <path>]
uv run ody-mcp traceability-report --state <db> [--out <path>]
uv run ody-mcp proposal-brief --state <db> --proposal <uuid> --revision <n> [--out <path>]
uv run ody-mcp contract-brief --state <db> --contract <uuid> --revision <n> [--out <path>]
uv run ody-mcp acceptance-brief --state <db> --candidate <uuid> [--out <path>]
```

`approve` previews one exact proposal revision, requires interactive
confirmation and then approves and applies it atomically. It is CLI-only and
must be run by the human — it is not exposed as an MCP tool, and agents must
not execute it on the human's behalf.

`approve`, `authorize-implementation`, `revoke-implementation`, `approve-checkpoint`,
`withdraw-checkpoint` and `accept-implementation` all preview an exact record and
require interactive human confirmation. They are available only through the CLI.

`handoff` and `story-graph` print to stdout. The seven renderers — `brief`,
`report`, `status-report`, `traceability-report`, `proposal-brief`,
`contract-brief` and `acceptance-brief` — write generated Markdown under
`.ody/` unless `--out` is given. None of them prompt or write to the database.

Always use `uv run` rather than activating a virtualenv. After changing dependencies in
`pyproject.toml`, run `uv lock` (or `uv sync`) and commit the updated `uv.lock`.

## Layout

- `src/ody_mcp/__init__.py` — exports `main` (CLI) and `build_server`; `__version__`.
- `src/ody_mcp/domain/knowledge.py` — `EngineeringRecord` variants (`Requirement`,
  `UserStory`, `Behavior`, `Decision`) and the `KnowledgeRecord` union.
- `src/ody_mcp/domain/proposals.py` — `ChangeProposal` / `ProposalRevision`,
  change operations, open questions and `Approval` domain models.
- `src/ody_mcp/domain/relationships.py` — `Relationship` / `RelationshipKind` edges with
  allowed source/target type rules.
- `src/ody_mcp/cli.py` — argparse entrypoint, including the separate human-only
  `approve`, `authorize-implementation`, `revoke-implementation`,
  `approve-checkpoint` and `accept-implementation` commands.
- `src/ody_mcp/profiles.py` — operating-profile tool manifest (`reader`, `drafter`,
  `implementer`, `reviewer`, `full`) and the startup gate rejecting an unknown profile,
  a profile/store mismatch or manifest drift.
- `src/ody_mcp/server.py` — `build_server(store)` factory and `@server.tool()` definitions.
- `src/ody_mcp/store.py` — SQLite persistence (`ProjectStore`) and schema validation.
- `src/ody_mcp/migrations.py` — sequential schema migrations (`CURRENT_SCHEMA_VERSION`).
- `src/ody_mcp/knowledge_store.py` — revisioned engineering record persistence.
- `src/ody_mcp/evidence_store.py` — append-only implementation and verification observations.
- `src/ody_mcp/implementation_store.py` — applied proposal scope and implementation authorization.
- `src/ody_mcp/relationship_store.py` — temporal relationship persistence and cycle checks.
- `src/ody_mcp/proposal_store.py` — proposal, revision and approval persistence, revision
  digests and current-revision tracking.
- `src/ody_mcp/application/proposal_drafting.py` — drafting and revision of proposals
  (no knowledge mutation, no graph revision change).
- `src/ody_mcp/application/proposal_workflow.py` — change-operation validation and
  application, and `ProposalValidator` applicability/eligibility checks.
- `src/ody_mcp/application/proposal_queries.py` — read-only proposal retrieval, listing
  and revision history.
- `src/ody_mcp/application/proposal_approval.py` — approval preview and atomic
  approve-and-apply used by the CLI `approve` command.
- `src/ody_mcp/application/` — use cases and document builders: queries, impact
  analysis, traceability, story graphs, proposal drafting/workflow/withdrawal/approval,
  implementation contracts and scope checks, verification status, candidates,
  checkpoints, reviews, acceptance and the generated-document renderers.
- `src/ody_mcp/models.py` — Pydantic models (`ProjectIdentity`, `ProjectSummary`).
- `src/ody_mcp/__main__.py` — enables `python -m ody_mcp`.
- `tests/` — pytest suite; one file per module (`test_<module>.py`).

## Reusable Agents and Skills

This repository is the authoritative source for Ody's
reusable engineering agents and skills.

Maintain reusable definitions in:

- `.opencode/agents/`
- `.opencode/skills/`

The user-facing entry point is `product-orchestrator`. It delegates
adaptively to `product-analyst`, `research-specialist`,
`independent-reviewer` and `engineering-lead`. The Engineering Lead
coordinates `software-architect`, `implementation-engineer` and
`quality-engineer`. Only the Engineering Lead may call the Ody proposal
drafting and revision tools. Human approval remains CLI-only.

Agent and skill definitions must remain project-independent.

Do not embed consumer-specific business requirements,
technology stacks, repository paths, or engineering decisions
in reusable definitions.

Consumer projects provide their own context through their
AGENTS.md, repository, and engineering knowledge.

Changes to reusable agents and skills should be synchronized
into consumer projects.

Do not modify a consumer project's engineering database
while developing or testing Ody.

Use isolated temporary databases for automated tests.

## Engineering Knowledge and Change Governance

Ody maintains persistent engineering knowledge and
versioned engineering change proposals.

### Engineering Knowledge

Use Ody when work depends on recorded requirements,
user stories, behaviors, architectural decisions,
relationships or engineering change history.

Distinguish between:

- Recorded engineering knowledge.
- Proposed engineering changes.
- Human-approved changes.
- Observed source code implementation.
- Verified implementation evidence.

Recorded or approved requirements do not prove that
the corresponding software has been implemented
or verified.

An empty engineering graph does not prove that
the project has no requirements or implementation.

### Engineering Change Proposals

Ody currently exposes 42 MCP tools across the `reader`, `drafter`,
`implementer`, `reviewer` and `full` profiles: 12 knowledge and impact read
tools (project summary, engineering handoff, record
retrieval/listing/search/history, relationships, story retrieval and
visualization, record provenance, impact analysis and traceability),
8 proposal tools and 22 implementation contract, evidence, candidate,
checkpoint and review tools.
Evidence is linked to an exact record revision and Git commit,
and recording it leaves the engineering graph and proposal approvals unchanged.

Use `get_story_graph` for a story diagram with evidence-backed status.
Use the commit being reviewed to establish the scope of the status and
report any gaps in acceptance-criterion coverage separately.

The proposal tools:

- `draft_change` — records a draft proposal (revision 1) describing intended
  engineering changes and their rationale.
- `revise_proposal` — appends a new immutable revision to an existing draft.
- `get_proposal` — retrieves one proposal revision, its digest, base graph
  revision and any recorded approval.
- `list_proposals` — browses proposals, optionally filtered by status.
- `get_proposal_history` — retrieves a proposal's revision history.
- `compare_proposal_revisions` — compares two saved revisions of a proposal.
- `withdraw_proposal` — withdraws a draft proposal, leaving prior revisions intact.
- `validate_proposal` — establishes technical applicability and approval
  eligibility for one exact revision.

Drafting and validation never mutate engineering knowledge or advance the
graph revision. Use proposals to preserve meaningful engineering intent,
rationale, decisions and unresolved questions.

Use optional proposal provenance for verbatim owner intent, explicit owner
decisions and source references that need to survive formalization. Use
`get_record_provenance` to inspect the exact applied proposal and approval
behind a recorded revision, when available.

A draft proposal is not agreed engineering knowledge.

Drafting records engineering intent; validation establishes applicability and
eligibility; human approval authorizes the change. Approval of engineering
knowledge does not by itself authorize source-code implementation — that
remains a separate human decision.

For implementation of an applied proposal, the owner runs
`authorize-implementation` in their terminal. Retrieve the recorded
contract and check its exact scope and freshness before delegating edits.
Only the owner runs the authorization command. Record verification against
the contract, the selected commit and the exact scoped record revisions.

### Revision and Concurrency

Retrieve the relevant engineering knowledge before
preparing or revising a proposal.

Use the graph revision associated with the knowledge
that informed the proposal.

Never invent a graph revision or silently rebase
a proposal onto newer engineering knowledge.

If a proposal or graph revision is stale:

- Retrieve the relevant current knowledge.
- Identify what has changed.
- Reconsider affected assumptions.
- Revise the proposal where appropriate.

Do not automatically retry a stale write using
the latest revision without reviewing the changes.

Historical proposal revisions remain historical.

Approval applies only to the exact revision identified
by the approval record.

### Validation and Authorization

Proposal validation establishes technical applicability
and approval eligibility.

It does not establish human agreement or authorization.

Unresolved blocking questions must remain visible
until they are resolved.

Human approval is performed only through the interactive Ody CLI:

```bash
uv run ody-mcp approve --state <db> --proposal <uuid> --revision <n> [--approver <name>]
```

This command previews the exact revision, requires interactive confirmation
(defaults to cancel) and applies it atomically. It must only be run by the
human. Agents must not execute it on the human's behalf, simulate human
confirmation, directly modify the database or bypass the proposal workflow.

After the human reports approval, retrieve the proposal
and relevant engineering knowledge to confirm its
recorded state.

Ody currently provides cooperative governance.
It is not an authenticated or isolated security boundary: the approver name is
unverified local input and the confirmation prompt checks human intent, not
identity.

### Communication

Explain proposed changes in terms of engineering
intent, customer outcomes, architectural consequences
and meaningful trade-offs.

Do not expose internal identifiers, database metadata
or revision details unless they help the human
understand or perform the current task.

Keep engineering discussions natural.

Do not create a proposal for every exploratory conversation, question or
hypothetical alternative.

Do not make unnecessary MCP calls. Retrieve knowledge or proposals only when
it could change the current recommendation or decision.

Avoid mandatory workflow locators, large tables and repetitive status reports.
Use identifiers, tables and structured summaries only when they genuinely aid
the current task.

Use Ody to support engineering judgment, not to
replace it with a rigid procedural workflow.

## Conventions

- Schema changes get a new numbered migration in `migrations.py`; never rewrite v1
  DDL in place. Migrations run explicitly via `ody-mcp migrate`, not on server startup.
- A migration changes `schema_version`, not `graph_revision` — only knowledge writes
  increment the graph revision.
- Keep `domain/` framework-free: no SQLite, MCP, CLI, or filesystem imports there.
- Add tools inside `build_server(store)` in `server.py` with full type hints and a one-line
  docstring; both feed the generated MCP schema, so keep them accurate.
- Prefer `async def` for tools that do I/O (network, files, subprocesses).
- Return JSON-serializable values (str, int, bool, dict, list) or Pydantic models.
- Keep the stdio transport clean: never print to stdout in server code — use
  `logging` (stderr) instead, or stdout will corrupt the MCP protocol stream.
- Match existing ruff settings (line length 100, import sorting, py312 target).

## Testing

- Every new tool gets at least a direct unit test of its underlying logic, plus a check
  that it is registered (via `mcp.Client(build_server(store))` + `list_tools()`).
- Use a temp `ProjectStore` fixture rather than touching a real database.
- Run `uv run pytest` and `uv run ruff check .` before finishing work.

## Do not

- Do not commit `.venv/`, `__pycache__/`, or build artifacts.
- Do not edit `uv.lock` by hand.
- Do not add a tool that silently mutates user data or makes destructive external calls
  without explicit confirmation parameters.
