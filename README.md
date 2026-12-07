# Ody

**A human-led software development workflow for building with AI in small, reviewable checkpoints.**

Start with a customer problem. Use AI specialists to challenge the idea, turn it
into behavior you can test, and build one approved checkpoint at a time. See
which files and functions changed, why they changed, and what the tests proved.
You decide when the specification is right, when coding can start, and when the
result is ready to accept.

Ody brings together an **agent team**, **engineering skills**, an **MCP server**,
and an **owner CLI**. The agents do the investigation, planning, implementation,
and review. The server preserves the decisions and evidence. Git supplies the
exact code version. The CLI records the decisions that belong to you.

[See the workflow](#how-a-feature-goes-from-idea-to-verified-code) ·
[Get started](#get-started) ·
[Commands](#cli-reference) ·
[Agents and skills](#agents-and-skills) ·
[Technical reference](docs/technical-reference.md)

## What Ody helps you solve

An agent tells you the feature is done. You have a large diff to review, a vague
test summary, and a product decision buried in an earlier chat. A teammate can
read the code and still struggle to tell which parts you agreed to build.

Ody makes that work reviewable from the beginning. Each checkpoint has a
concrete outcome, planned files and functions, acceptance checks, and a starting
Git commit. You can challenge the scope before edits, inspect the actual diff
afterward, and connect a passing check to the behavior it covers. If you change
your mind, the record shows what changed and which decisions or evidence need
another look. A fresh session can pick up from the project state.

| What Ody records | What that gives you |
| --- | --- |
| **Versioned engineering records** | Requirements, stories, behavior, and design decisions keep their history. You can trace a rule back to the proposal and owner approval that introduced it. |
| **Digest-bound owner decisions** | Ody checks the fingerprint of the revision or plan you previewed before recording approval. A changed proposal or plan needs a fresh review. |
| **One scoped checkpoint at a time** | An approved plan identifies the intended files, functions, and checks. Ody compares the candidate's actual changed paths with the plan and the contract. |
| **Immutable Git candidates** | Review and acceptance point to a full commit hash. A new commit gets its own candidate and needs verification for that code. |
| **Durable reviews and evidence** | Findings, proposed resolutions, test observations, and criterion coverage stay with the candidate or the exact code and record revision they describe. |
| **Handoff from recorded state** | A fresh session can see the relevant approvals, checkpoint, candidate, open findings, acceptance, and available next actions. |

## How a feature goes from idea to verified code

```mermaid
flowchart LR
    A["Explore the idea"] --> B["Specify behavior"]
    B --> C["Owner approves scope and plan"]
    C --> D["Build and review one checkpoint"]
    D --> E["Owner accepts the candidate"]
    D -->|Feedback| D
    E --> F["Hand off or plan the next checkpoint"]
```

The example below uses ODyseAI, an app that maintains a business profile. A
suggested change to opening hours should reach the profile only after the person
managing it confirms the change. In this workflow, the **engineering owner** is
the person approving what the team builds.

Run the terminal examples from the `ody-mcp` checkout after
[setting up a project](#get-started). The agents return the proposal, record,
checkpoint, and candidate IDs as you go. Use those values for the shell
variables in the examples.

### Explore the customer problem

Talk to the Product Orchestrator in plain language. Ask it to inspect current
behavior and challenge your assumptions before turning the idea into work.

> Help me design a correction flow for a business profile. What could lead to
> the wrong information being saved? Walk me through the current code and the
> choices that matter. Keep this at discussion level.

The Product Analyst can identify what the customer needs to control. The
Independent Reviewer can ask what happens if someone dismisses a suggestion.
The Software Architect can walk through how the screen, confirmation rule, and
database write would fit together. Explore business rules, code, architecture,
or delivery in the same session.

### Proposals and validation

**Specification-driven development** means recording the agreed requirement,
its rationale, and the design decisions that constrain it. **Behavior-driven
development** makes the agreement observable through concrete examples.

| Given | When | Then |
| --- | --- | --- |
| The saved closing time is 5 pm | ODyseAI suggests 6 pm | The stored closing time stays at 5 pm. |
| The saved time is 5 pm and the suggestion is 6 pm | The business owner confirms | The stored closing time becomes 6 pm. |
| The saved time is 5 pm and the suggestion is 6 pm | The business owner declines | The stored closing time stays at 5 pm. |

When you're ready to formalize the decision, ask the Engineering Lead to draft
and validate a proposal. It uses `draft_change`, `revise_proposal`, and
`validate_proposal` to preserve revisions and surface conflicts and open
questions. Review the exact change while the existing requirements are still
in effect.

### Human approval

The engineering owner previews and applies the exact proposal revision in an
interactive terminal. This step records the agreed specification.

```bash
uv run ody-mcp proposal-brief \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision"

uv run ody-mcp approve \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision"
```

### Implementation authorization

Make a separate decision about what the agent may build. The **implementation
contract** pins the approved record revisions, the Git baseline, and the allowed
paths. Choose paths from your repository and set `ody_record_id` to the first
approved behavior, such as keeping the saved value when ODyseAI makes a
suggestion. Readiness checks the behavior criteria in the authorized contract,
so keep the contract as narrow as the outcome you want to accept. Repeat
`--record` or `--allow` when the approved unit needs additional scope.

```bash
ody_baseline_commit="$(git -C "$ody_project" rev-parse HEAD)"

uv run ody-mcp authorize-implementation \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision" \
  --record "$ody_record_id" --baseline-commit "$ody_baseline_commit" \
  --allow src/ --allow tests/
```

If scope changes, the agent can draft a new contract revision. The owner
authorizes that revision or revokes the current one with
`revoke-implementation`. The earlier decisions remain in history.

### Approve one checkpoint

Ask for the smallest outcome you can review in one sitting. For this example,
the first checkpoint could show that a suggestion leaves the saved value alone.
Ask for the intended behavior, expected files and functions, success and
failure cases, and the checks that will tell you whether it works.

The Implementation Engineer proposes the plan with
`start_implementation_checkpoint`. Ody stores it as proposed and records the
checkpoint's starting commit. Read the generated brief, then approve it in your
terminal when the plan is clear.

```bash
uv run ody-mcp brief --state "$ody_state" --checkpoint "$ody_checkpoint_id"

uv run ody-mcp approve-checkpoint \
  --state "$ody_state" --checkpoint "$ody_checkpoint_id"
```

If the proposed checkpoint is too broad, use `withdraw-checkpoint` with the
same `--state` and `--checkpoint`, plus `--reason "Split suggestion from confirmation"`.
Ody keeps the withdrawn plan and its reason, and the agent can propose a smaller
replacement.

### Build and review the exact candidate

For new behavior or a bug fix, the Implementation Engineer normally starts
with a focused test that fails for the expected reason, then makes the
smallest change that passes. The agent runs permitted checks and brings you
the diff, observed results, and anything still uncertain. Ask it to walk you
through each changed file and function. Start with what the customer sees,
follow the request through the code, then ask where an AI model makes a decision,
which tools it calls, and what application code or human approval controls.

When you authorize a candidate commit, the agent registers and attaches the
exact hash using `register_implementation_candidate` and
`attach_implementation_candidate`. Ody checks it against the approved path
scope. The Quality Engineer independently checks that commit, and the workflow
records the observed verification and findings against the code that was
reviewed. A failing check, missing criterion, or unresolved blocking finding
stays visible.

### Accept and hand off

Ask the agent to read `get_acceptance_readiness`. When ready, inspect the
acceptance brief and run the owner's command for the attached candidate.
Ody checks readiness again when it records the decision.

```bash
uv run ody-mcp acceptance-brief \
  --state "$ody_state" --candidate "$ody_candidate_id"

uv run ody-mcp accept-implementation \
  --state "$ody_state" --candidate "$ody_candidate_id" \
  --checkpoint "$ody_checkpoint_id"

uv run ody-mcp handoff --state "$ody_state" --contract "$ody_contract_id"
```

The handoff returns the accepted commit, relevant decisions, evidence,
remaining blockers, and available actions. Use `report` for a readable
checkpoint report or `status-report` for a project overview. In the next
session, ask the agent to recover the current state and propose one step.

### Story graph and completion

This captured story graph shows the correction example while verification was
still in progress. Confirmation had passing evidence, and the decline behavior
still needed a check. The same view can be generated for any recorded story
and commit with `story-graph`.

![A correction story at one Git commit shows passing confirmation evidence and a missing decline check.](docs/images/ody-story-graph.png)

In a separate disposable lifecycle check, a proposal went through an approved
checkpoint, a registered candidate, recorded verification and review, and
owner acceptance. A fresh handoff recovered the same accepted commit. The check
exercised the application with fixtures. The current model-driven
OpenCode workflow still needs a full pilot. [Current status](docs/roadmap-status.md)

## Get started

Use Python 3.12+ and [uv](https://docs.astral.sh/uv/). From the `ody-mcp`
checkout, initialize Ody for a Git repository and keep its state outside the
code worktree.

```bash
uv sync

ody_project="/absolute/path/to/your-project"
ody_state="$HOME/.local/share/ody/projects/your-project/engineering.sqlite3"

uv run ody-mcp init --project "$ody_project" --state "$ody_state" --name "Your project"
uv run ody-mcp status --state "$ody_state"
```

For an existing Ody project, use its registered path and state file. See the
[migration runbook](docs/migrating-a-project.md) when upgrading an existing
database.

### Connect OpenCode

Install the agents, skills, and shared permission configuration into the
project's `.opencode/` directory. Merge the following server entry into its
OpenCode V2 configuration and substitute your absolute paths.
[OpenCode setup](.opencode/README.md)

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

Open the consumer repository in OpenCode and select `product-orchestrator`.
Ask, “Show me what Ody knows about this project, then help me plan one
checkpoint.” OpenCode is the documented agent setup. Another MCP client can
use the same local stdio command, with its own discovery and permissions.

### Open the engineering board

Add `"--board"` to the end of the `ody` server's command array in
`opencode.json`. When OpenCode connects to that server, Ody starts the
read-only board using the same project and database. Bookmark
[the local board](http://127.0.0.1:8344/?live=1) and open it while the server
is connected. The page refreshes every 20 seconds.

Each project can choose its own port by appending `"--board-port", "8345"`
to the command array. If the port is busy, Ody reports the board error on
stderr and continues serving MCP tools.

To start the board independently, run this from your project directory.
Point `uv` at your Ody checkout with `--project` to keep your working directory.

```bash
uv run --project /absolute/path/to/ody-mcp ody-mcp board
```

Ody uses the database configured for the project's OpenCode `ody` server and
opens the board on localhost. Pass `--state /path/to/engineering.sqlite3` to
select a database directly, or `--no-open` to print the link for manual opening.
The board refreshes every 20 seconds while the terminal command is running.
Press Ctrl+C to stop it.

**Pipeline** shows saved drafts, approved scope, and recorded checkpoints in their
implementation stages on supported schemas. **Proposals & approvals** shows owner
decisions and links to proposal briefs generated in the default `.ody/proposals/`
directory for the exact revision. Checkpoint cards open their Markdown brief.
**Story graph** shows approved relationships and a separately labeled preview
of relationships proposed in drafts. Milestone documents can be linked as
references in proposal provenance. The board reads its workflow state from Ody.

## Agents and skills

The eight agents divide responsibility so you can get a product challenge, a
technical explanation, an implementation, and a separate review without
managing several chats.

| Role | What you get |
| --- | --- |
| **Product Orchestrator** | Your starting point for discussion, decisions, and coordination. |
| **Product Analyst** | Customer outcomes, business rules, and questions that need your judgment. |
| **Research Specialist** | Focused investigation with sources and uncertainty. |
| **Independent Reviewer** | A separate challenge to assumptions, proposals, and trade-offs. |
| **Engineering Lead** | Versioned proposals, impact analysis, and engineering coordination. |
| **Software Architect** | Design alternatives and walkthroughs of how the code and systems fit together. |
| **Implementation Engineer** | Scoped implementation and test-driven changes after authorization. |
| **Quality Engineer** | Independent checks, criterion coverage, and review findings. |

Skills give those roles reusable methods for discovery, requirements, domain
modeling, behavior specification, architecture, research, impact analysis,
proposal writing, implementation, verification, and code review.
[Agent definitions](.opencode/agents/) · [Skills](.opencode/skills/)

### Record types

| Record | What it answers |
| --- | --- |
| **Requirement** | What constraint, rule, or outcome must the system satisfy? |
| **User story** | Who needs the outcome and why? |
| **Behavior** | What can we observe, and which acceptance criteria prove it? |
| **Decision** | What choice did we make, which options did we consider, and why? |

Ody links these records so you can ask what a changed rule affects and which
behaviors still lack proof. [Relationship semantics](docs/relationship-semantics.md)

## CLI reference

All commands start with `uv run ody-mcp`. Use `--help` after a command for its
arguments. The CLI previews the exact record for owner decisions and requires
an interactive confirmation.

| Task | Commands |
| --- | --- |
| Inspect and resume | `status`, `handoff`, `story-graph`, `board` |
| Read decision briefs | `proposal-brief`, `contract-brief`, `brief`, `acceptance-brief` |
| View reports | `report`, `status-report`, `traceability-report` |
| Approve a plan or change scope | `approve`, `authorize-implementation`, `revoke-implementation`, `approve-checkpoint`, `withdraw-checkpoint` |
| Accept reviewed work | `accept-implementation` |
| Set up and maintain a project | `init`, `serve`, `migrate` |

### Optional OpenCode shortcuts

The ODyseAI project has its own `/ody/…` Markdown commands. These are
project-level shortcuts for the orchestrator. The terminal commands above are
the owner actions. In another project, use the same workflow in plain language
or add the shortcuts to that project's OpenCode setup.

| When you want to | OpenCode shortcuts |
| --- | --- |
| Understand or make a decision | `/ody/discuss <topic>`, `/ody/decide <question>`, `/ody/explain <topic> [plain\|technical\|agentic]` |
| Plan, build, and review | `/ody/checkpoint <outcome>` (or `/ody/plan`), `/ody/build <checkpoint>`, `/ody/review <checkpoint>`, `/ody/change <checkpoint> <correction>` |
| Accept or resume | `/ody/accept <checkpoint>` previews readiness and gives you the owner CLI command. `/ody/resume [story]` shows the recorded state and next action. |
| Inspect Git and verification | `/ody/git`, `/ody/ci <run-or-commit>`, `/ody/verify <scope>` |
| Prepare or deliver a release | `/ody/pr`, `/ody/merge`, `/ody/check-release`, `/ody/deploy`, `/ody/rollback` use the consumer project's configured tools and approval rules. |

Use `/ody/help` or `/ody/help build` to see arguments, examples, and outputs.
[Conversation examples](WORKING-WITH-ODY.md)

## MCP server and tools

The Model Context Protocol server gives compatible clients structured access to
42 tools. Its five launch profiles are `reader`, `drafter`, `implementer`,
`reviewer`, and `full`. Choose a profile with `serve --profile`. Your client
and host environment control filesystem, shell, and other execution permissions.
[Tool inventory](docs/tool-inventory.md) · [Operating profiles](docs/technical-reference.md#operating-profiles)

Ody stores observations from agents and people. Your tests, builds, and checks
run through the project's tools. Git path checks evaluate changes when asked,
and host permissions control edits during a session. Local role attribution
relies on the configured client and account. For the trusted runner,
cross-client verification, and packaging work, see the
[project status](docs/roadmap-status.md).

## Development

```bash
uv run pytest
uv run ruff check .
```

[Contribution guidance](AGENTS.md) ·
[Technical reference](docs/technical-reference.md) ·
[Manual agent scenarios](docs/agent-scenarios.md) ·
[V2 roadmap](ODY-V2-ROADMAP.md)
