# Ody MCP

**Shared engineering knowledge for teams that build with AI.** Ody records
what the team agreed to build, what the owner authorized, and which behaviors
were verified on a particular Git commit.

The [Model Context Protocol](https://modelcontextprotocol.io) gives compatible
clients access to the same Ody project. Git holds the code and its history.
Conversation history belongs to each client, so a new session can recover the
decisions it needs from Ody and resume from an exact commit. The full agent
workflow has been verified in OpenCode. Cross-client and team workflows are
planned in the V2 roadmap.

[Get started](#get-started) · [Workflow](#how-a-feature-goes-from-idea-to-verified-code) · [Scenarios](#example-scenarios) · [CLI reference](#cli-reference) · [MCP tools](#mcp-server-and-tools) · [V2 roadmap](ODY-V2-ROADMAP.md)

![Captured terminal output showing Ody project status on schema v7 and two passing correction tests.](docs/images/ody-cli.png)

*Actual CLI output and test results from a disposable ODyseAI correction demo.
The [story graph below](#story-graph-and-completion) shows what evidence the tests
provided and what still needs checking.*

## Get started

Ody requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). From the
`ody-mcp` repository, install the dependencies:

```bash
uv sync
```

Initialize a database for a project. Replace the project path with the actual
repository path and choose a state path outside the worktree:

```bash
ody_project="/absolute/path/to/odyseai"
ody_state="$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"

uv run ody-mcp init \
  --project "$ody_project" \
  --state "$ody_state" \
  --name "ODyseAI"

uv run ody-mcp status --state "$ody_state"
```

For an existing project, use the state path already registered for it. The
status command shows its schema version and engineering graph revision.

### Database and schema

`init` creates a new database at **schema v7** with an empty engineering graph.
Existing databases at schema v5 or later support the knowledge and proposal
tools. Implementation evidence requires v6 or later. Implementation contracts
require v7. Run an explicit migration when upgrading an existing database:

```bash
uv run ody-mcp migrate --state "$ody_state"
```

Keep experiments in a separate initialized database. Use owner approval to
bring agreed product knowledge into the real project.

### Connect OpenCode

Install the reusable agents, skills, and shared permission configuration in the
consumer project's `.opencode/` directory. Merge the following server registration
into that project's OpenCode V2 configuration. Use the actual Ody installation,
repository, and database paths. [OpenCode setup and role permissions](.opencode/README.md)

```json
{
  "mcp": {
    "servers": {
      "ody": {
        "type": "local",
        "codemode": false,
        "command": [
          "uv", "run", "--directory", "/absolute/path/to/ody-mcp",
          "ody-mcp", "serve",
          "--project", "/absolute/path/to/odyseai",
          "--state", "/absolute/path/to/engineering.sqlite3"
        ]
      }
    }
  }
}
```

Open a fresh OpenCode session in the consumer project and start with
`product-orchestrator`. A first prompt could be:

> Show me what Ody has recorded for this project. Then help me clarify a feature
> idea. Keep the discussion read-only until I ask for a proposal.

### Connect another MCP client

Use the same `ody-mcp serve` command and absolute paths in the client's local
stdio MCP configuration. The server checks that the supplied project directory
matches the one registered in the database. Review the client's tool permissions
before enabling write operations. For interactive tool inspection:

```bash
npx @modelcontextprotocol/inspector uv run ody-mcp serve \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
```

## What Ody helps teams solve

A developer picks up a feature in a fresh chat. The code and tests are in Git,
but the owner’s decision, the approved scope, and the reason for the latest
change may be spread across previous conversations. Ody gives that developer
and their agent a project record they can retrieve before making changes.

- **Recover the decision.** Look up the linked story, requirement, behavior,
  and architecture decision. Their revision history lets you see what changed
  and, where available, which approved proposal established it.
- **Check the scope before editing.** Explore ideas in conversation, turn an
  agreed change into a proposal, and ask the owner for a separate implementation
  contract. If a scoped requirement or behavior changes, Ody can flag the contract
  as stale.
- **Show what was verified.** Tie observed checks to the behavior revision and
  Git commit. A reviewer can see the test evidence and identify what still
  needs checking before accepting the work.

## How a feature goes from idea to verified code

Consider a business owner who wants ODyseAI to suggest corrections to business
hours. The owner should have the final say over what gets saved.

```mermaid
flowchart LR
    A["Agree on behavior"] --> B["Approve proposal"]
    B --> C["Authorize one scope"]
    C --> D["Test, implement, review"]
    D --> E["Verify the commit"]
```

### 1. Turn the idea into behavior you can test

Start with the Product Orchestrator and describe the rule in plain language.

> ODyseAI can suggest a new closing time. The business owner's confirmation
> is required before saving it. Explore the cases we need to agree on before
> preparing a proposal.

The Product Analyst can clarify the cases. The Independent Reviewer can challenge
assumptions, such as whether suggesting a new time should itself change the
saved value. Given a saved closing time of **5 pm** and a suggestion of **6 pm**,
the owner can agree on these outcomes:

| When | Then |
| --- | --- |
| A correction is suggested | The saved time stays at 5 pm. |
| The owner confirms it | The saved time becomes 6 pm. |
| The owner declines it | The saved time stays at 5 pm. |

### 2. Review the proposal and authorize the first checkpoint

The Engineering Lead records the agreed rules and examples in a draft. It
validates the revision and can compare it with a previous draft if you make
changes during review. You [approve the exact proposal revision](#human-approval)
that reflects your decision. Then you [authorize the implementation scope](#implementation-authorization)
for the first checkpoint, such as suggestion and confirmation.

The handoff to the Implementation Engineer includes the contract ID, the
behavior to implement, the likely code paths, and the checks planned for that
checkpoint.

### 3. Build and review one change at a time

For new behavior and fixes, the Implementation Engineer starts with a test
that fails for the expected reason. It makes the smallest change that passes
the test and reruns the related checks. The Quality Engineer independently
checks the diff against the approved acceptance criteria and identifies any
gaps.

Review the diff and observed test results before accepting the checkpoint.
Record verification against the accepted Git commit, including the behavior
revision, checked criteria, method, outcome, and evidence reference. The
[next reviewer](#example-scenarios) can retrieve that result even in a fresh
session. [Prompts for each checkpoint](WORKING-WITH-ODY.md)

## Story graph and completion

![Rendered Ody story graph showing passing confirmation checks, missing evidence for declining a correction, and incomplete verification for the story.](docs/images/ody-story-graph.png)

The disposable demo ran two passing tests, one for suggesting a correction
and one for confirming it. The graph shows passing evidence for those checks
and a gap for declining the correction. The story stays **Verification
incomplete** on the selected commit.

Find the story with `list_records(kind="story")` or `search_records` and call
`get_story_graph(story_id, source_commit)`. The result includes the linked
records, acceptance criteria, evidence statuses, and Mermaid source. To export
the same diagram from a terminal, set `ody_story_id` and `ody_source_commit` to
the story ID and full Git commit hash.

```bash
uv run ody-mcp story-graph --state "$ody_state" --story "$ody_story_id" \
  --source-commit "$ody_source_commit" > story.mmd
```

For each current record revision, the graph derives its status from the latest
recorded result for each verification method on the selected commit. Use the
[implementation contract report](#implementation-contracts-2-tools) to check
coverage by individual acceptance criterion. Read older revisions or commits
to see the evidence behind earlier decisions.

## Example scenarios

### A developer picks up an existing requirement

> Find the approved behavior for declining a correction. Show me the
> current contract, the files where the rule belongs, and the first test
> you would write. Wait for me to authorize the checkpoint.

The engineer retrieves the exact records and scopes the next code change.
A missing authorization or superseded requirement goes back to the owner
before edits begin.

### A customer reports a regression

> The saved time changed before I confirmed the suggestion. Reproduce it
> on the affected commit and show me which approved rule it violates.

The reviewer checks the existing behavior, reproduces the failure, and
links it to a criterion. The engineer can then propose a focused fix and
rerun the regression test after authorization.

### A policy change may affect other work

> We are considering allowing a manager to confirm corrections. Which
> stories, decisions, and tests depend on the current owner-only rule?

The Lead follows the relationship graph, identifies affected work, and
presents the decision to the owner. An approved revision updates the agreed
rule and gives the team a new basis for scope and verification.

### A teammate or another agent takes over

> Resume from this story, contract, and full Git commit. Tell me what
> passed, what still needs evidence, and which decision is waiting for me.

The receiver retrieves the approved scope from Ody and compares the handoff
with the actual checkout. The team can pick up from the last accepted checkpoint
using Git and Ody as references. [Cross-client handoff roadmap](ODY-V2-ROADMAP.md)

### A reviewer needs to decide if a checkpoint is ready

> Show the acceptance criteria for this contract on the commit I’m
> reviewing. For each one, show the check, result, and evidence.

The Quality Engineer opens the report for that commit and explains failed
checks and uncovered criteria. The owner can accept the checkpoint or ask
for another focused change. [Verification guidance](.opencode/skills/verification/SKILL.md)

## CLI reference

| Command | Use it to |
| --- | --- |
| `init` | Initialize a database for one project. |
| `status` | Inspect project identity, schema version, and graph revision. |
| `migrate` | Upgrade an existing database explicitly. |
| `serve` | Launch a local stdio MCP server from a configured client. |
| `story-graph` | Export a story graph for a Git commit as Mermaid. |
| `approve` | Preview and apply an exact proposal revision in the owner’s terminal. |
| `authorize-implementation` | Authorize an exact implementation scope as the owner. |

Run `uv run ody-mcp --help` for the command list or use `--help` on a subcommand.

## Proposals and validation

A proposal records intended changes and open questions against a base graph
revision. Each revision has a digest and remains in history. Optional
`provenance` carries the original owner intent, explicit owner decisions, and
source references. The Lead can submit operations inline or use a JSON document
under `.ody/proposals/`. [Proposal authoring skill](.opencode/skills/engineering-proposals/SKILL.md)

Validation simulates the proposed operations in a rollback transaction. Use
its result to see whether the revision is current, whether changes apply
cleanly, and whether blocking questions need a decision. The owner decides
whether the proposal describes the behavior the team should build.

## Human approval

Set `ody_proposal_id` and `ody_revision` to the exact values returned by the
Lead. The owner runs the command in an interactive terminal and confirms
after reading its preview.

```bash
uv run ody-mcp approve \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision"
```

The preview identifies the exact revision, digest, and proposed operations.
On confirmation, Ody verifies the previewed state and applies the revision
in one transaction. The result records the approval and advances the engineering
graph revision. Approval applies once per proposal. [Approval implementation](src/ody_mcp/application/proposal_approval.py)

## Implementation authorization

After a proposal is applied, the owner selects which approved requirement
and behavior revisions may be implemented. Set `ody_record_id` to an eligible
record ID. Repeat `--record` for a subset of the proposal, or omit it to
preview all eligible records.

```bash
uv run ody-mcp authorize-implementation \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision" \
  --record "$ody_record_id"
```

The owner reviews the scope and acceptance criteria before confirming.
Share the resulting contract ID with the Implementation and Quality Engineers.
They can confirm which revisions it covers and whether any have been superseded.

### Governance limitations

Ody records approvals and scope through the local owner workflow. Approver
names are local input. The host and client determine which tools and files
an agent can access, so use the [OpenCode role permissions](.opencode/README.md#authority-boundaries)
alongside the Ody contract and review the scope for each checkpoint.

## MCP server and tools

Ody exposes **21 tools** over local stdio. The server uses the Python
`mcp` SDK and returns structured results. [Tool registration](src/ody_mcp/server.py)

### Knowledge and impact (10 tools)

| Tool | Result |
| --- | --- |
| `get_project_summary` | Project identity, schema version, and graph revision. |
| `get_record` | Latest or exact revision of an engineering record. |
| `list_records` | Paginated records with an optional kind filter. |
| `search_records` | Case-insensitive text search across current record content. |
| `get_record_history` | Recorded revisions of one record in order. |
| `get_record_provenance` | Applied proposal and recorded approval for a record revision, when available. |
| `get_relationships` | Active links to a record, optionally at an earlier graph revision. |
| `get_story` | A story with its requirements, behaviors, decisions, and relationships. |
| `get_story_graph` | Story context, Mermaid source, and verification status for a selected commit. |
| `analyze_impact` | Potentially affected records and the relationship paths to them. |

### Proposals (7 tools)

| Tool | Result |
| --- | --- |
| `draft_change` | Saves the first revision of a draft proposal. |
| `revise_proposal` | Appends a revision to an existing draft. |
| `get_proposal` | A requested revision with its digest, base graph revision, and any approval. |
| `list_proposals` | Paginated proposals with an optional status filter. |
| `get_proposal_history` | Metadata and digests for the saved revisions of a proposal. |
| `compare_proposal_revisions` | Differences in metadata, operations, open questions, and ordering. |
| `validate_proposal` | Applicability and approval eligibility for an exact revision. |

### Implementation evidence (2 tools)

| Tool | Result |
| --- | --- |
| `record_implementation_evidence` | Appends authorized source and verification references for an exact record revision and commit. |
| `list_implementation_evidence` | Lists observations by record revision, optionally filtered to a full commit hash. |

Supply `confirmed=true` after obtaining authorization to record evidence.
Each entry can include the check, outcome, summary, test paths, and references.
A retry with the same ID and content returns the original observation.

### Implementation contracts (2 tools)

| Tool | Result |
| --- | --- |
| `list_implementation_contracts` | Saved contracts for an applied proposal. |
| `get_implementation_contract` | Authorized scope and freshness, with verification status when supplied a full commit hash. |

For contract-based verification, record evidence with the `contract_id` and
the behavior's checked `verification.acceptance_criterion_ids`. The report
uses evidence scoped to that contract and commit. Passing coverage requires
passing observations for the scoped records and criteria, with current failed
or blocked checks reported.

## Development

Run the checks from the repository root. [Engineering guidelines](AGENTS.md)

```bash
uv run pytest
uv run ruff check .
```

### Project layout

| Where | What lives there |
| --- | --- |
| [`src/ody_mcp/domain/`](src/ody_mcp/domain/) | Requirements, stories, behaviors, decisions, proposals, and contract types. |
| [`src/ody_mcp/application/`](src/ody_mcp/application/) | Knowledge queries, proposals, impact analysis, and verification reports. |
| [`store.py`](src/ody_mcp/store.py) and [`migrations.py`](src/ody_mcp/migrations.py) | SQLite project state and versioned schema upgrades. |
| [`server.py`](src/ody_mcp/server.py) and [`cli.py`](src/ody_mcp/cli.py) | MCP registration and command-line entry points. |
| [`.opencode/`](.opencode/) and [`tests/`](tests/) | Reusable workflow configuration and automated checks. |

## Adding tools

1. Implement the query or operation in the appropriate application or storage
   module.
2. Register it inside `build_server(store)` with type hints and a concise
   docstring. Return a Pydantic model for structured results.
3. Test the behavior on a temporary project database and check registration
   with the MCP client's `list_tools()`. Restart the server to test the updated
   tool catalog in the client.
