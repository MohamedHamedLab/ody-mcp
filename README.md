<h1 align="center">Ody MCP</h1>

<p align="center"><strong>Behavior-driven, specification-led delivery for human-owned AI engineering.</strong></p>

<p align="center">
Ody turns requirements into explicit behavior, user stories, acceptance criteria and small checkpoint plans. The human owner keeps authority; agents do the work and leave Git-bound evidence.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="Behavior-driven" src="https://img.shields.io/badge/behavior--driven-yes-success">
  <img alt="Specification-led" src="https://img.shields.io/badge/specification--led-yes-blueviolet">
  <img alt="Human-led" src="https://img.shields.io/badge/human--led-owner%20authority-orange">
  <img alt="MCP tools: 37" src="https://img.shields.io/badge/MCP_tools-37-informational">
  <img alt="Schema 22" src="https://img.shields.io/badge/schema-22-purple">
  <img alt="Local stdio" src="https://img.shields.io/badge/transport-stdio-lightgrey">
</p>

## Why Ody?

AI coding agents are useful, but the work around them is fragile:

- **Context dies with the chat.** A new session re-derives intent from memory, or guesses. The requirement, the approved scope and the last decision are gone.
- **Approval blurs into chat text.** “Looks good” does not say which revision, which paths or which tests. Nobody can prove later what the owner actually approved.
- **“Done” is often unproven.** The agent says the tests pass; the commit, the check output and the review finding are not linked.
- **Teams need an audit trail.** A merged change should trace back to an approved story, an approved checkpoint, a reviewed commit and a recorded acceptance.

Ody keeps those facts in a local graph and delivery ledger. The owner still makes the decisions. Agents do the work and leave evidence.

## Principles

- **Behavior before code.** Start from the user outcome and the observable behavior. Acceptance criteria describe what the user sees, including failure paths, not what the implementation happens to do.
- **Specification, not chat memory.** Requirements, stories, behaviors, decisions, scope and checks are versioned records. A new session reads them instead of re-inventing them.
- **Human-led authority.** The owner approves the exact story and checkpoint and accepts the reviewed candidate. Agents may draft, implement and verify, but not authorize their own work.
- **Evidence over assertion.** Work is tied to an exact commit, changed paths, observed tests and review findings. "Done" means recorded evidence, not a confident message.
- **Traceability by design.** A merged change can be followed back to the requirement, behavior, approved plan, reviewed commit and owner acceptance.

## What Ody gives you

- **🎯 Behavior-first delivery.** Requirements become observable behavior and acceptance criteria before implementation. Failure paths are part of the agreed behavior.
- **📐 Specification ledger.** Requirements, stories, behaviors, decisions, scope and checks live in one revisioned graph. The specification survives the chat.
- **🧭 Durable context.** `get_engineering_handoff` returns the project, approved context, active checkpoint, candidate, verification, reviews, blockers and next actions in one read-only call.
- **🔐 Human-led authority.** A story is saved as a versioned revision with a digest. The owner approves that exact revision and accepts the reviewed candidate; agents cannot approve their own work.
- **📌 Checkpoint-sized work.** Each checkpoint records one objective, a structured plan, its file scope, its checks and its risks. Work stays small and reviewable.
- **🧾 Git-bound evidence.** Verification is recorded against an exact engineering record revision and an immutable commit. Branches, tags and dirty trees are not candidates.
- **👀 Review before acceptance.** Findings bind to the exact candidate. Blocking findings stay open until resolved, accepted as a risk or waived by the owner.
- **📊 A delivery record you can inspect.** The local board, handoff and generated reports show status, traceability, acceptance evidence and the story graph.
- **🧩 Agent roles with real boundaries.** Five operating profiles expose 26 to 37 tools, and the bundled OpenCode permissions separate reading, drafting, implementing and reviewing.

## How it works

```mermaid
graph LR
    A["Requirement"] --> B["Native story draft"]
    B --> C["Checkpoint plan"]
    C --> D{"Owner approval"}
    D --> E["Agent builds in approved scope"]
    E --> F["Record candidate and checks"]
    F --> G["Review findings"]
    G --> H{"Owner acceptance"}
    H --> I["Story PR and merge"]
    I --> J["Resume next checkpoint"]
```

The active flow is **requirement → native story draft → checkpoint plan → owner approval → build → candidate and evidence → review → owner acceptance → story PR/merge → resume**. Schema 22 adds native story revisions and approvals, plus the implementation authorities that scope each checkpoint.

## Quickstart

Requires **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/).

```sh
uv sync --locked

uv run ody-mcp init \
  --project <project-path> \
  --state <database-path> \
  --name "<project-name>"

uv run ody-mcp serve \
  --project <project-path> \
  --state <database-path> \
  --profile full \
  --board --board-port 8344
```

`init` creates the local database for one project. `serve` starts the stdio MCP server and the read-only board on loopback. Keep the state database outside the agent's worktree, and use a separate database for experiments.

## Register with OpenCode

Register the server as `ody` so tool permissions use the `ody_<tool>` action names. Merge this into the consumer's `.opencode/opencode.jsonc`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "ody": {
        "type": "local",
        "codemode": false,
        "command": [
          "uv", "run", "--directory", "/path/to/ody-mcp",
          "ody-mcp", "serve",
          "--project", "/path/to/project",
          "--state", "/path/to/engineering.sqlite3",
          "--profile", "full"
        ]
      }
    }
  }
}
```

`codemode: false` exposes each Ody tool directly under its `ody_<tool>` name. The reusable agents, skills and permission baseline live in [.opencode](.opencode/README.md).

## The `/ody/` workflow

The OpenCode commands wrap the delivery loop. They prepare work and show evidence; they do not approve it.

| Command | What it does |
| --- | --- |
| `/ody/start <requirement>` | Inspect current work and draft native stories with checkpoint outlines. |
| `/ody/story <story or requirement>` | Discuss or revise a native story draft. |
| `/ody/checkpoint <story or checkpoint>` | Prepare the next detailed checkpoint plan for owner review. |
| `/ody/discuss <story or checkpoint> [question]` | Answer questions about a saved plan, read-only. |
| `/ody/change <change>` | Assess a change to accepted work and route it to a story, revision or renewed approval. |
| `/ody/approve <story or checkpoint>` | Show the exact saved plan and the owner's interactive approval command. |
| `/ody/build <checkpoint>` | Build within the saved checkpoint approval; `--dry-run` stops before edits. |
| `/ody/verify <scope>` | Run the agreed checks and report observed evidence. |
| `/ody/git [status\|diff\|history] [target]` | Inspect Git state read-only. |
| `/ody/review <checkpoint>` | Explain the candidate, its files, evidence and unresolved findings. |
| `/ody/accept <checkpoint>` | Show readiness, review blockers and the owner's acceptance command. |
| `/ody/pr <story>` | Prepare the story PR and its evidence after the end-to-end check. |
| `/ody/ci <run or commit>` | Explain the actual CI result. |
| `/ody/merge <pull request>` | Check the reviewed head and CI before the owner decides to merge. |
| `/ody/resume [milestone or story]` | Recover the last accepted checkpoint, evidence and next action. |

## Owner-only decisions 🔐

These commands are interactive and run in the owner's terminal. Agents cannot run them, and the bundled OpenCode policies block recognizable approval commands.

| Command | Decision recorded |
| --- | --- |
| `approve-story --state <db> --story <id> --revision <n>` | Approve one exact story revision and establish its checkpoint authority. |
| `approve-checkpoint --state <db> --checkpoint <id>` | Approve one proposed checkpoint and its plan before work starts. |
| `authorize-implementation --state <db> --contract <id> --revision <n>` | Authorize an exact contract revision, including its baseline and path scope. |
| `revoke-implementation --state <db> --contract <id> --revision <n> --reason "..."` | Revoke one authorized revision with an attributed reason. |
| `accept-implementation --state <db> --candidate <id> --checkpoint <id>` | Accept the exact reviewed candidate after previewing readiness. |

Approval is **cooperative local governance**, not an authenticated security boundary. Names are local input, and the host still controls what an agent can access.

## Operating profiles

`serve --profile` controls how much of the tool surface a client sees. `full` is the default.

| Profile | Tools | Use it for |
| --- | --- | --- |
| `reader` | 26 | Read-only status, handoff, knowledge and evidence inspection. |
| `drafter` | 27 | Story drafting on top of reader access. |
| `implementer` | 33 | Checkpoint work, scope staging, candidates and evidence. |
| `reviewer` | 29 | Independent review and finding lifecycle. |
| `full` | 37 | All active tools, including every role's additions. |

Profiles restrict tool exposure, not OS access. The [tool inventory](docs/tool-inventory.md) lists every tool, its profile and its principal failure.

## Board, handoff and reports

Start `serve` with `--board` to open the read-only board on `127.0.0.1`. It has four tabs, with Pipeline and Delivery files sharing one view:

- **Pipeline / Delivery files** — the consumer project's Markdown delivery records.
- **Stories** — native story revisions, checkpoint status and evidence.
- **Story graph** — recorded relationships and derived verification.

<img alt="Ody story graph" src="docs/images/ody-story-graph.png" width="720">

For a fresh session, `get_engineering_handoff` is the intended entry point. It returns bounded approved context, contract freshness, the active checkpoint, the candidate, derived verification, reviews, blockers and available next actions — an index, not a dump of every record.

Terminal reporting:

- `status-report` — the engineering handoff as a generated project status document.
- `traceability-report` — graph structure errors separated from advisory gaps.
- `report` — one checkpoint's recorded build and observed results.
- `brief` — one checkpoint plan as a digest-bound Markdown brief.
- `contract-brief` — one contract revision to read before authorizing it.
- `acceptance-brief` — one candidate's acceptance preview.
- `story-graph` — a story graph for a Git commit as Mermaid.

## What Ody records

- **Engineering knowledge** — requirements, stories, behaviors, decisions and their relationships, with revision history.
- **Story delivery** — native story revisions, digests, approvals and ordered checkpoint outlines.
- **Implementation authority** — contract revisions with baseline commit, allowed and prohibited paths, exclusions and work type.
- **Checkpoints** — one plan, its lifecycle events, its attached candidate and completion summary.
- **Evidence** — verification references against an exact record revision and commit, with the check, outcome and test paths.
- **Candidates** — one immutable commit per registration, with the scope verdict computed at that commit.
- **Reviews and findings** — candidate-bound reviews, severity, blocking status and resolution history.
- **Acceptance** — the candidate, pinned facts, accepted risks, owner, time and digest.

Legacy proposal tables and code remain only for upgrading older databases and reading historical approvals. Proposal tools, CLI commands and board views are not exposed.

## Honest limits

- Ody is **not an autonomous coder**. It is the behavior, specification and delivery layer around one; people own the decisions.
- Ody is **not a security boundary**. Profiles, permissions and approval rules are cooperative.
- Recorded evidence is **not verification by itself**. Ody does not execute a candidate's tests, scans or builds; it records observations the caller asserts, against an exact revision and commit.
- Acceptance means the owner judged this exact candidate; it does **not** mean the code is correct.
- Scope checking is **path-level detection, not prevention**. It reports out-of-scope change; it cannot block an edit, and symbol-level restrictions are unsupported.
- OpenCode is the only verified end-to-end client. Other clients need real registration, discovery and permission testing.
- A candidate is one immutable commit. Branches, tags, `HEAD` and dirty trees are intentionally refused.

## Documentation and development

- [Technical reference](docs/technical-reference.md) — CLI, tools, contracts, freshness, storage and schema history.
- [Feature delivery playbook](docs/feature-delivery-playbook.md) — the delivery path and where each step stops.
- [Working with Ody](WORKING-WITH-ODY.md) — the short owner walkthrough.
- [Agent scenarios](docs/agent-scenarios.md) — manual checks for the eight agent roles.
- [Migration runbook](docs/migrating-a-project.md) — back up, migrate and verify an existing database.
- [Roadmap status](docs/roadmap-status.md) — what is built and what is deliberately deferred.
- [Agent coordination layer](.opencode/README.md) — roles, skills, MCP registration and authority boundaries.
- [AGENTS.md](AGENTS.md) — the project's agent working agreement.

Verify the repository:

```sh
uv sync --locked
uv run ruff check src tests
uv run pytest -q
```

The merged release reports `uv run pytest -q` → **1095 passed** and `uv run ruff check src tests` → clean. CI runs the same checks in [verify.yml](.github/workflows/verify.yml).

Upgrade an existing database with `uv run ody-mcp migrate --state <database-path>` after taking a backup. Migration preserves earlier records and approvals; it does not manufacture native approvals or Git evidence.

No license has been declared for this repository.
