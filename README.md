# Ody

**A human-led engineering system that keeps the reasoning, the decisions and the evidence behind the code.**

Ody is human-led. Agents investigate, draft, implement and review, but you decide. Approving a proposal, authorising implementation, revoking that authorisation, approving a checkpoint plan and accepting a candidate are CLI-only commands you run in your terminal; none of them is exposed to an agent as a tool.

Ody is specification-driven. Requirements, user stories, behaviours and decisions are versioned before code exists, and a change reaches the knowledge graph only through a proposal you approve.

Ody is behaviour-driven. Agreement is written as concrete Given/When/Then examples and acceptance criteria with stable identities, so a test can point at the exact rule it proves instead of at prose an agent can reinterpret.

Ody is evidence-bound. Every claim about the code is tied to an exact record revision, an exact commit and named criteria, and Ody refuses to report a behaviour as verified when a criterion is uncovered or the evidence belongs to another commit.

Ody is not a project tracker and does not replace Jira. It is not an autonomous coding agent and does not decide what is correct. It records what you decided, what was authorised, what was observed and what you accepted. It detects out-of-scope change rather than preventing an edit, and its identities are unauthenticated local input: cooperative governance on a trusted machine, not a security sandbox.

[Lifecycle](#how-a-change-moves-through-ody) · [Get started](#get-started) · [Commands](#cli-reference) · [Board](#the-local-engineering-board) · [Technical reference](docs/technical-reference.md)

## What Ody helps you solve

- **Knowledge that outlives the conversation.** A fresh session, a different client or a colleague recovers what was agreed, authorised, observed and accepted without the earlier chat.
- **No single-provider lock-in.** Ody is a stdio MCP server over SQLite; the state belongs to the project, not to a model or a client.
- **Specialists, with recorded separation.** Analyst, architect, reviewer, implementer and quality engineer each have a defined role, and the reviewer is not the author approving their own work.
- **The transformation is recorded.** Idea → behaviour → acceptance criteria → proposal → owner approval → contract → plan → code → evidence → acceptance, each step durable and retrievable.
- **Scope you can check.** The contract names allowed and prohibited paths and a baseline commit; the check compares the real diff, including untracked files.
- **A board instead of a transcript.** What is in flight, what is blocked and what is waiting for the owner.

## How a change moves through Ody

```mermaid
flowchart TD
    E["Explore the problem"] --> P["Draft and validate a proposal"]
    P --> A{"Owner approves the exact revision"}
    A -->|"CLI, bound to the revision digest"| C["Contract: scoped records, baseline commit, allowed and prohibited paths"]
    C --> Z{"Owner authorises implementation"}
    Z -->|"CLI"| K["Checkpoint plan: approach, files, functions, checks"]
    K --> B{"Owner approves the plan"}
    B -->|"CLI, bound to the plan digest"| I["Implement and test in small steps"]
    I --> R["Register an immutable candidate commit"]
    R --> S["Check the diff against the contract paths and the plan file list"]
    S --> V["Record evidence for the exact revision, commit and criteria"]
    V --> F["Record review findings"]
    F --> Q["Derive acceptance readiness"]
    Q --> D{"Owner accepts the exact candidate"}
    D -->|"CLI"| X["Accepted candidate; drift is reported later"]
```

Each owner decision is separate and recorded. Proposal approval binds to the digest of the exact revision shown to you; checkpoint approval binds to the plan digest. The contract records the baseline commit the work starts from. From schema 21, each checkpoint also records the `HEAD` commit it was proposed at, and a candidate must descend from it.

Scope is checked at specific moments, not continuously. When a plan is proposed, its files and function files must fall inside the contract's allowed paths. When a candidate is registered, its changed paths are classified against the contract's allowed and prohibited paths; when it is attached to a checkpoint, its changed paths must also fall inside the approved plan's file list, and its contract scope verdict must be clean. `check_implementation_scope` repeats the contract-path comparison on demand against the working tree or a candidate commit. Editing itself is never blocked: an agent with filesystem access can write outside scope, and Ody reports it afterwards.

## Reviewing one exact candidate

The review path is where Ody differs from a specification tool. Checks, evidence, findings and readiness all point at one immutable commit and one exact record revision.

```mermaid
flowchart TD
    C["Quality Engineer runs checks on the exact candidate commit"] --> E["Evidence recorded against record revision, commit and criterion ids"]
    E --> S["Derived status per behaviour"]
    S --> T["not verified / partially verified / failed / blocked / stale / verified"]
    T --> F["Findings: severity, blocking flag, lifecycle status"]
    F --> G{"Blocking finding still open?"}
    G -->|"yes"| H["Cannot be closed by the person who raised it or proposed its resolution"]
    G -->|"no"| R["Acceptance readiness"]
    H --> R
    R --> O{"Owner decides"}
    O -->|"accept"| A["Acceptance recorded for this exact candidate"]
    O -->|"do not accept"| N["Work stays open; a new contract revision or candidate may follow"]
```

The derived status is not stored. It is recomputed from the observations that match the record revision and commit, and the six values mean different things:

| Status | Meaning |
| --- | --- |
| Not verified | No applicable passing observation covers the behaviour. |
| Partially verified | Some scoped criteria have passing observations and others do not. |
| Failed | An applicable observation recorded a failed check. |
| Blocked | An applicable observation recorded a blocked check. |
| Stale | The evidence belongs to another record revision or commit. |
| Verified | A passing observation covers every scoped criterion at this exact revision and commit. |

For an aggregate, failed and blocked outrank everything else; stale is reported only when nothing applicable is passing or partial. Acceptance readiness consumes the contract's freshness, the candidate's stored scope verdict, derived coverage, reviews and findings, and reports blockers separately from advisories and from what it did not check. `eligible` means no known blocker was found, not that the code is correct.

## The local engineering board

To start the board with OpenCode, append `"--board"` to the `ody` server's
command array in the project's `opencode.json`. Ody serves the board alongside
MCP using the configured project and database. While OpenCode is connected
to Ody, open [the local board](http://127.0.0.1:8344/?live=1). The board is
read-only and refreshes every 20 seconds.

- **Pipeline** shows recorded drafts, approved scope and checkpoint stages.
  Checkpoint cards open their Markdown briefs once the project has saved checkpoints.
- **Proposals & approvals** shows recorded owner decisions and links to Markdown
  briefs saved for the exact proposal revision in `.ody/proposals/`.
- **Story graph** shows approved engineering relationships and a labeled preview
  of relationships in draft proposals. Milestone context can be saved as a
  reference on a proposal.

Use `"--board-port", "8345"` to give another project a separate port. If the
port is busy, Ody reports the board error on stderr and keeps serving MCP tools.

To open the board independently, run this from your project directory:

```bash
uv run --project /absolute/path/to/ody-mcp ody-mcp board
```

Pass `--state /path/to/engineering.sqlite3` to select a database directly,
`--port 0` for a free port, or `--no-open` to print the browser link. Stop
the standalone board with Ctrl+C.

## Get started

Use Python 3.12+ and [uv](https://docs.astral.sh/uv/). From the `ody-mcp` checkout, initialize Ody for a Git repository and keep its state outside the code worktree.

```bash
uv sync

ody_project="/absolute/path/to/your-project"
ody_state="$HOME/.local/share/ody/projects/your-project/engineering.sqlite3"

uv run ody-mcp init --project "$ody_project" --state "$ody_state" --name "Your project"
uv run ody-mcp status --state "$ody_state"
```

For an existing project, use its registered path and state file. See the [migration runbook](docs/migrating-a-project.md) when upgrading an existing database.

### Connect OpenCode

Install the agents, skills and shared permission configuration into the project's `.opencode/` directory. Merge the following server entry into its OpenCode V2 configuration and substitute your absolute paths. [OpenCode setup](.opencode/README.md)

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
          "--project", "/absolute/path/to/your-project",
          "--state", "/absolute/path/to/engineering.sqlite3"
        ]
      }
    }
  }
}
```

Open the consumer repository in OpenCode and select `product-orchestrator`. Ask, "Show me what Ody knows about this project, then help me plan one checkpoint." Another MCP client can use the same local stdio command with its own discovery and permissions.

## Agents and skills

The eight agents divide responsibility so you can get a product challenge, a technical explanation, an implementation and a separate review without managing several chats.

| Role | What you get |
| --- | --- |
| **Product Orchestrator** | Your starting point for discussion, decisions and coordination. |
| **Product Analyst** | Customer outcomes, business rules and questions that need your judgment. |
| **Research Specialist** | Focused investigation with sources and uncertainty. |
| **Independent Reviewer** | A separate challenge to assumptions, proposals and trade-offs. |
| **Engineering Lead** | Versioned proposals, impact analysis and engineering coordination. |
| **Software Architect** | Design alternatives and walkthroughs of how the code and systems fit together. |
| **Implementation Engineer** | Scoped implementation and test-driven changes after authorization. |
| **Quality Engineer** | Independent checks, criterion coverage and review findings. |

Skills give those roles reusable methods for discovery, requirements, domain modelling, behaviour specification, architecture, research, impact analysis, proposal writing, implementation, verification and code review. [Agent definitions](.opencode/agents/) · [Skills](.opencode/skills/)

Ody records four kinds of engineering knowledge. A **requirement** states a constraint, rule or outcome the system must satisfy. A **user story** says who needs the outcome and why. A **behaviour** says what can be observed and which acceptance criteria prove it. A **decision** records the choice, the options considered and the reason. Ody links them so you can ask what a changed rule affects and which behaviours still lack proof. [Relationship semantics](docs/relationship-semantics.md)

## CLI reference

All commands start with `uv run ody-mcp`. Use `--help` after a command for its arguments. Every command here is defined in the CLI parser.

- **Inspect and resume:** `status`, `handoff`, `story-graph`, `board`.
- **Read decision briefs:** `proposal-brief`, `contract-brief`, `brief`, `acceptance-brief`.
- **Render reports:** `report`, `status-report`, `traceability-report`.
- **Owner decisions (interactive, CLI-only):** `approve`, `authorize-implementation`, `revoke-implementation`, `approve-checkpoint`, `withdraw-checkpoint`, `accept-implementation`.
- **Set up and maintain a project:** `init`, `serve`, `migrate`.

The six owner commands preview the exact record, require an interactive terminal and a confirmation that defaults to cancel, and are never exposed as MCP tools. `--help` prints the command list.

## MCP server and tools

Ody exposes 42 tools over local stdio, at schema 21, with five operating profiles: `reader`, `drafter`, `implementer`, `reviewer` and `full`. Choose a profile with `serve --profile`. Profiles limit which tools a server exposes; they do not stop the same OS account from editing files or opening the database directly. [Tool inventory](docs/tool-inventory.md) · [Operating profiles](docs/technical-reference.md#operating-profiles)

The contract, evidence, candidate, checkpoint and review tools are described in the [technical reference](docs/technical-reference.md). The handoff bundle is the intended way for a fresh session to start: it reports approvals, contract freshness, the active checkpoint, the candidate, derived verification, reviews, recorded acceptance and available next actions, inside one read-only snapshot.

## What this does not prove

- **Evidence is recorded, not executed.** Ody stores what a caller reports. It does not run tests, builds or scans, and it does not independently observe that a command was run. Evidence provenance is caller-asserted.
- **Identities are unauthenticated.** Approver and reviewer names are local input, and the confirmation prompt checks human intent, not identity.
- **Scope and plan checks detect, they do not prevent.** An agent with filesystem access can edit outside the contract. The plan's file list is enforced only when a candidate is attached, not while editing, and symbol-level restrictions are unsupported.
- **No full end-to-end lifecycle run has been performed.** Each piece is covered by unit and integration tests, including an in-process test that drives contract, checkpoint, candidate, evidence and handoff, and one owner-operated approval has been completed in isolation. None of that exercises owner CLI approval, authorization, acceptance and an MCP client in one real run.
- **One client is verified.** OpenCode is the only verified end-to-end client. Other clients have discovery evidence at most; their roles, permissions and handoff are not proven.
- **Acceptance is a judgement, not a guarantee.** It records that you accepted this exact candidate with the facts then recorded. It does not mean the code is correct, and a later drift report is how accepted work is revisited.

The project status, deferred work and next steps are in [Roadmap status](docs/roadmap-status.md).

## Development

```bash
uv run pytest
uv run ruff check .
```

[Contribution guidance](AGENTS.md) · [Technical reference](docs/technical-reference.md) · [Working with Ody](WORKING-WITH-ODY.md) · [Manual agent scenarios](docs/agent-scenarios.md) · [Tool inventory](docs/tool-inventory.md)
