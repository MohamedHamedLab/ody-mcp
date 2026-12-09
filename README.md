<h1 align="center">Ody MCP</h1>

<p align="center"><strong>Behavior first. Written down. Approved by a human.</strong></p>

<p align="center">
Ody turns a requirement into clear user behavior, a written specification, small checkpoint plans and proof tied to the actual code commit. The human owner approves the plan and accepts the result; agents do the work and leave evidence.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="Behavior first" src="https://img.shields.io/badge/behavior-first-success">
  <img alt="Written specification" src="https://img.shields.io/badge/written-specification-blueviolet">
  <img alt="Human approved" src="https://img.shields.io/badge/human-approved-orange">
  <img alt="MCP tools: 37" src="https://img.shields.io/badge/MCP_tools-37-informational">
  <img alt="Schema 22" src="https://img.shields.io/badge/schema-22-purple">
  <img alt="Local stdio" src="https://img.shields.io/badge/transport-stdio-lightgrey">
  <img alt="OpenCode" src="https://img.shields.io/badge/OpenCode-supported-blueviolet">
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude_Code-supported-blueviolet">
  <img alt="Codex" src="https://img.shields.io/badge/Codex-supported-blueviolet">
</p>

## Why Ody?

AI coding agents are useful, but the work around them is fragile:

- **The chat forgets.** A new session rebuilds intent from memory, or guesses. The requirement, the approved scope and the last decision are gone.
- **“Looks good” is not approval.** It does not say which revision, which files or which tests. Nobody can prove later what the owner approved.
- **“Done” is often just a claim.** The agent says tests pass, but the commit, the output and the review are not linked.
- **Teams need a clear trail.** A merged change should show its requirement, approved plan, reviewed commit and owner acceptance.

Ody keeps those facts in a local record. The owner still makes the decisions. Agents do the work and leave evidence.

## Principles

- **Start with behavior, not code.** Describe what the user will see, including what happens when something fails. Then build.
- **Write the specification down.** Requirements, stories, behaviors, decisions, scope and checks are saved as versioned records. A new chat reads them instead of guessing.
- **The human owner decides.** The owner approves the exact story and checkpoint and accepts the reviewed result. Agents may draft, build and check, but cannot approve their own work.
- **Show proof, not claims.** Work is tied to one exact commit, the files it changed, the tests that ran and the review findings. "Done" means recorded evidence.
- **Every change has a trail.** You can follow a merged change back to the requirement, the behavior, the approved plan, the reviewed commit and the owner's acceptance.

## What Ody gives you

- **🎯 Starts with what the user will see.** Requirements become visible behavior and acceptance checks before code. Failure cases are included.
- **📐 A written record that survives the chat.** Requirements, stories, behaviors, decisions, scope and checks are saved and versioned. A new session reads them.
- **🧭 Context that survives a new chat.** `get_engineering_handoff` returns the current project, approved context, active checkpoint, the exact code commit under review, test evidence, reviews, blockers and next action in one read-only call.
- **🔐 The owner decides what is approved.** A story is saved as a versioned revision with a fingerprint. The owner approves that exact revision and accepts the reviewed result; agents cannot approve their own work.
- **📌 Small, reviewable pieces of work.** Each checkpoint has one objective, a plan, a file scope, checks and risks.
- **🧾 Proof tied to the actual commit.** Test evidence is recorded against one exact record revision and one fixed commit. Branches, tags and dirty working trees cannot be used as the reviewed commit.
- **👀 Review before sign-off.** Findings are tied to the exact commit under review. Blocking findings stay open until fixed, accepted as a risk, or waived by the owner.
- **📊 A status view you can inspect.** The local board, handoff and generated reports show progress, the approval trail, acceptance evidence and the story graph.
- **🧩 Each agent has a limited job.** Five operating profiles expose 26 to 37 tools, and the bundled OpenCode permissions separate reading, drafting, building and reviewing.

## How it works

```mermaid
graph LR
    A["Requirement"] --> B["Story draft"]
    B --> C{"Owner approves story"}
    C --> D["Checkpoint plan"]
    D --> E{"Owner approves checkpoint"}
    E --> F["Agent builds in approved scope"]
    F --> G["Record the exact commit and checks"]
    G --> H["Review findings"]
    H --> I{"Owner accepts result"}
    I --> J["Story PR, CI and merge"]
    J --> K["Resume next checkpoint"]
```

The active flow is **requirement → story draft → owner approves story → checkpoint plan → owner approves checkpoint → build → the exact commit and evidence → review → owner accepts the result → story PR/CI/merge → resume**. The final checkpoint also verifies the story's end-to-end check.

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

`init` creates the local database for one project. `serve` starts the stdio MCP server and the read-only board on loopback. The generated harness configs default to `.ody/state/engineering.sqlite3` so they run immediately. For a real project, move the state database outside the agent's worktree, update the state path in each generated config, and use a separate database for experiments.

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

## Works with OpenCode, Claude Code and Codex

Ody's agents, skills and commands are authored once in `.opencode/` and generated
into the layouts each harness expects. See [docs/harnesses.md](docs/harnesses.md)
for the full matrix and per-harness installs.

| Harness | Agents | Skills | Commands | MCP config |
| --- | --- | --- | --- | --- |
| OpenCode (canonical) | `.opencode/agents/` | `.opencode/skills/` | `/ody/start` | `opencode.jsonc` |
| Claude Code | `.claude/agents/` | `.claude/skills/` | `/ody-start` | `.mcp.json` |
| Codex | `.codex/agents/` | `.agents/skills/` | `ody-start` skill | `.codex/config.toml` |

OpenCode commands keep OpenCode's `agent: product-orchestrator` binding. Generated
Claude and Codex commands do not keep that binding; they run in the active agent.
Initialize a project with `uv run ody-mcp init ...` first and make sure `ody-mcp` is on
`PATH` (or adjust the command) and the state path in the generated MCP config.

Regenerate every harness from the canonical source and verify it:

```sh
python scripts/render_harnesses.py --write
python scripts/render_harnesses.py --check
```

Agent/command Markdown (including Codex command-skill Markdown), `CLAUDE.md` and
Codex **agent** TOML carry a generated marker; `.codex/config.toml` is
local-editable and preserved, and copied skills, `.claude/settings.json`,
`.mcp.json` and the skill manifests are generated but unmarked. The
`.ody-manifest.json` files are trusted generated metadata that let the generator
detect and clean deleted or renamed canonical skills; a malformed or unsafe
manifest makes `--write` refuse cleanup.

Generated configs are convenience wrappers, not security boundaries. Only
OpenCode is verified end-to-end; the Claude Code and Codex artifacts are
verified by static tests only, not by running those clients. Claude Code
collapses path-scoped edit and shell permissions into whole-project
`Edit`/`Write`/`Bash`, gives the quality engineer broad edit, lets `Skill` load
any available skill, and does not deny edits to workflow-control files. Codex
registers the server with `--profile full`, so every role sees the full 37-tool
surface with no per-agent MCP, subagent, path or web scoping; the generated
agents do not configure per-agent skill lists even though Codex supports skill
config. Its read-only `features.shell_tool = false` is unverified and
owner-command denial is instruction-only.

## Write the requirement

Put the requirement in your project, not in Ody's generated state. A simple convention is:

```text
delivery/<milestone>/REQUIREMENTS.md
```

Include:

- The user or role.
- The outcome they need.
- The normal behavior.
- The failure or refusal case.
- What is in scope and out of scope.
- Fixed constraints.
- Any decision the owner has not made yet.

Start from the file:

```text
/ody/start <milestone> delivery/<milestone>/REQUIREMENTS.md
```

You can also run `/ody/start <milestone>` and paste the requirement text. Ody reads the exact text, checks the engineering handoff and relevant code and tests, then drafts native stories with checkpoint outlines. The requirement is not approved just because it was saved.

Do not put requirements under `.ody/`; that directory is generated state.

## The `/ody/` workflow

The OpenCode commands wrap the delivery loop. They prepare work and show evidence; they do not approve it.

| Command | What it does |
| --- | --- |
| `/ody/start <requirement>` | Inspect existing work and draft native stories with checkpoint outlines. The story is not approved yet. |
| `/ody/story <story or requirement>` | Discuss or revise a native story draft. |
| `/ody/checkpoint <story or checkpoint>` | After the story is approved, prepare the next detailed checkpoint plan for owner review. |
| `/ody/discuss <story or checkpoint> [question]` | Answer questions about a saved plan, read-only. |
| `/ody/change <change>` | Assess a change to accepted work and route it to a story, revision or renewed approval. |
| `/ody/approve <story or checkpoint>` | Show the exact CLI command for the owner to approve a story or checkpoint. |
| `/ody/build <checkpoint>` | Build inside the approved checkpoint scope; `--dry-run` stops before edits. |
| `/ody/verify <scope>` | Run the agreed checks and report observed evidence. |
| `/ody/git [status\|diff\|history] [target]` | Inspect Git state read-only. |
| `/ody/review <checkpoint>` | Explain the exact commit under review, its files, evidence and unresolved findings. |
| `/ody/accept <checkpoint>` | Show readiness, review blockers and the owner's exact acceptance command. |
| `/ody/pr <story>` | Prepare the story PR after the end-to-end check. |
| `/ody/ci <run or commit>` | Explain the actual CI result. |
| `/ody/merge <pull request>` | Check the reviewed head and CI before the owner decides to merge. |
| `/ody/resume [milestone or story]` | Recover the last accepted checkpoint, evidence and next action. |

## From requirement to merged story

1. **Write the requirement.** Use a file under `delivery/<milestone>/REQUIREMENTS.md`, or paste the text.
2. **Draft stories.** `/ody/start <milestone> <file-or-text>` checks existing work and saves native story drafts with checkpoint outlines.
3. **Review the story.** `/ody/story <story>` revises the draft. `/ody/discuss <story> <question>` answers questions read-only.
4. **Approve the story.** `/ody/approve <story>` shows the exact `approve-story` command. The owner runs it in a terminal.
5. **Plan the first checkpoint.** `/ody/checkpoint <story>` prepares the first ready-to-plan checkpoint, with its scope and checks.
6. **Approve the checkpoint.** `/ody/approve <checkpoint>` shows the exact `approve-checkpoint` command. The owner runs it.
7. **Build.** `/ody/build <checkpoint>` builds inside the approved scope and records the exact commit, progress and observed checks. Use `--dry-run` to inspect the plan first.
8. **Verify and review.** `/ody/verify <scope>` runs the agreed checks. `/ody/review <checkpoint>` explains the exact commit, its files, evidence and unresolved findings.
9. **Accept the result.** `/ody/accept <checkpoint>` shows readiness and the exact `accept-implementation` command. The owner runs it.
10. **Repeat checkpoints.** Go back to step 5 for each remaining checkpoint. The final checkpoint verifies the story's end-to-end check.
11. **Open the story PR.** `/ody/pr <story>` prepares the PR after the end-to-end check is verified.
12. **Check CI.** `/ody/ci <run-or-commit>` explains the actual CI result.
13. **Check merge readiness.** `/ody/merge <pull-request>` checks the reviewed head, accepted checkpoint commits and CI. The owner decides whether to merge.
14. **Resume.** `/ody/resume` recovers the last accepted checkpoint and next action in a fresh chat.

`/ody/approve` and `/ody/accept` only show the exact owner command. They do not record the decision. The owner runs the interactive CLI command.

`authorize-implementation` is only needed when an approved checkpoint scope is materially revised. It is not part of the normal first pass.

## Owner-only decisions 🔐

These commands are interactive and run in the owner's terminal. OpenCode policies and Claude settings block recognizable command forms; Codex relies on instructions. No generated config records the decision for the owner.

| Command | Decision recorded |
| --- | --- |
| `approve-story --state <db> --story <id> --revision <n>` | Approve one exact story revision and establish its checkpoint authority. |
| `approve-checkpoint --state <db> --checkpoint <id>` | Approve one proposed checkpoint and its plan before work starts. |
| `authorize-implementation --state <db> --contract <id> --revision <n>` | Authorize an exact contract revision, including its baseline and path scope. |
| `revoke-implementation --state <db> --contract <id> --revision <n> --reason "..."` | Revoke one authorized revision with an attributed reason. |
| `accept-implementation --state <db> --candidate <id> --checkpoint <id>` | Accept the exact reviewed commit after previewing readiness. |

Approval is a local human workflow, not an identity check. Names are local input, and the host still controls what an agent can access.

## Operating profiles

`serve --profile` controls how much of the tool surface a client sees. `full` is the default.

| Profile | Tools | Use it for |
| --- | --- | --- |
| `reader` | 26 | Read-only status, handoff, knowledge and evidence inspection. |
| `drafter` | 27 | Story drafting on top of reader access. |
| `implementer` | 33 | Checkpoint work, scope staging, reviewed commits and evidence. |
| `reviewer` | 29 | Independent review and finding lifecycle. |
| `full` | 37 | All active tools, including every role's additions. |

Profiles restrict tool exposure, not OS access. The [tool inventory](docs/tool-inventory.md) lists every tool, its profile and its principal failure.

## Board, handoff and reports

Start `serve` with `--board` to open the read-only board on `127.0.0.1`.

- **Pipeline** shows checkpoint cards in To do, In progress, Awaiting review, and Accepted. Filter by milestone or story, or open a checkpoint to read its plan and result.
- **Delivery files** groups Markdown checkpoints under their stories.
- **Stories** shows the project’s stories, including native story revisions and evidence where available.
- **Story graph** shows the delivery hierarchy and any relationships recorded in Ody’s database.

The screenshot below shows the running Pipeline board with a fictional library project.

![Ody checkpoint board showing a fictional library project across four status columns](docs/images/ody-checkpoint-board.png)

For a fresh session, `get_engineering_handoff` is the intended entry point. It returns bounded approved context, contract freshness, the active checkpoint, the exact commit under review, derived verification, reviews, blockers and available next actions — an index, not a dump of every record.

Terminal reporting:

- `status-report` — the engineering handoff as a generated project status document.
- `traceability-report` — the engineering trail, plus graph structure errors separated from advisory gaps.
- `report` — one checkpoint's recorded build and observed results.
- `brief` — one checkpoint plan as a digest-bound Markdown brief.
- `contract-brief` — one contract revision to read before authorizing it.
- `acceptance-brief` — one reviewed commit's acceptance preview.
- `story-graph` — a story graph for a Git commit as Mermaid.

## What Ody records

- **Engineering knowledge** — requirements, stories, behaviors, decisions and their relationships, with revision history.
- **Story delivery** — native story revisions, fingerprints, approvals and ordered checkpoint outlines.
- **Approved scope** — the starting commit, allowed and prohibited files, exclusions and work type.
- **Checkpoints** — one plan, its events, the exact commit under review and a completion summary.
- **Evidence** — checks and outcomes recorded against an exact record revision and commit, with test paths.
- **Candidates** — one fixed commit per registration, with the scope check for that commit.
- **Reviews and findings** — reviews tied to the exact commit, severity, blocking status and resolution history.
- **Acceptance** — the reviewed commit, pinned facts, accepted risks, owner, time and fingerprint.

Legacy proposal tables and code remain only for upgrading older databases and reading historical approvals. Proposal tools, CLI commands and board views are not exposed.

## Honest limits

- Ody is **not a coding agent**. It is the behavior, specification and delivery layer around one. People make the decisions.
- Ody is **not a security check**. Profiles, permissions and approval rules are local rules, not identity checks.
- Recorded evidence is **not proof by itself**. Ody does not run your tests, scans or builds; it records what the caller observed against an exact revision and commit.
- Acceptance means the owner approved this exact commit. It does **not** mean the code is correct.
- Scope checks report files outside the approved list. They do **not** block edits, and they cannot restrict individual functions or symbols.
- OpenCode is the only verified end-to-end client. Generated Claude Code and Codex artifacts are verified by static tests only, not by running those clients; other clients need real registration, discovery and permission testing.
- A candidate is the one fixed commit being reviewed. Branches, tags, `HEAD` and dirty trees are rejected on purpose.

## Documentation and development

- [Technical reference](docs/technical-reference.md) — CLI, tools, contracts, freshness, storage and schema history.
- [Feature delivery playbook](docs/feature-delivery-playbook.md) — the delivery path and where each step stops.
- [Working with Ody](WORKING-WITH-ODY.md) — the short owner walkthrough.
- [Agent scenarios](docs/agent-scenarios.md) — manual checks for the eight agent roles.
- [Migration runbook](docs/migrating-a-project.md) — back up, migrate and verify an existing database.
- [Roadmap status](docs/roadmap-status.md) — what is built and what is deliberately deferred.
- [Agent coordination layer](.opencode/README.md) — roles, skills, MCP registration and authority boundaries.
- [Harness support](docs/harnesses.md) — generating OpenCode, Claude Code and Codex artifacts.
- [AGENTS.md](AGENTS.md) — the project's agent working agreement.

Verify the repository:

```sh
uv sync --locked
uv run ruff check src tests scripts
uv run pytest -q
```

The merged release reports `uv run pytest -q` → **1145 passed** and `uv run ruff check src tests scripts` → clean. CI runs the same checks in [verify.yml](.github/workflows/verify.yml).

Upgrade an existing database with `uv run ody-mcp migrate --state <database-path>` after taking a backup. Migration preserves earlier records and approvals; it does not manufacture native approvals or Git evidence.

No license has been declared for this repository.
