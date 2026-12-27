<h1 align="center">Ody MCP</h1>

<p align="center"><strong>The local memory, real test verifier, and visual board for any AI coding agent.</strong></p>

<p align="center">
Ody MCP is <strong>not</strong> another AI model, chat app, or IDE. It plugs into the AI coding tool you already use (OpenCode, Claude Code, Codex, or any MCP client) so your AI remembers what you built across chats, runs real tests instead of claiming they passed, and updates a live local board — without making you click approve ten times.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-blue">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Local-first SQLite" src="https://img.shields.io/badge/local--first-SQLite-purple">
  <img alt="MCP stdio" src="https://img.shields.io/badge/transport-MCP%20stdio-lightgrey">
  <img alt="OpenCode" src="https://img.shields.io/badge/OpenCode-supported-blueviolet">
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude_Code-supported-blueviolet">
  <img alt="Codex" src="https://img.shields.io/badge/Codex-supported-blueviolet">
</p>

## Why Ody MCP? (vs. Plain AI Chat or Built-In Agentic Coding)

Most AI coding tools are great at writing code inside one chat window — and messy the moment a project grows past one session. Ody MCP keeps the AI you already love and fixes the parts chat alone cannot:

| Problem | Plain AI Chat / Provider Agent | Your AI + Ody MCP |
| --- | --- | --- |
| **Memory across chats** | Start a new chat and explain the project all over again. | Run `/ody/resume` for a 1-call snapshot from your saved records and SQLite Knowledge Graph. |
| **Did the tests really pass?** | The AI *says* "all tests pass!" even when it skipped or misread a run. | `verify_checkpoint` runs your real `.ody.toml` commands directly (`shell=False`), records exit codes and SHA-256 digests, and refuses to stamp dirty working trees. |
| **Where are we right now?** | Progress is buried inside hundreds of chat messages. | Live local Kanban Board, Feature Map, and zoomable SVG Story & Knowledge Graph update automatically. |
| **Too many approvals vs. chaos** | Either micromanage every edit or let the agent run blind. | Pick a **risk lane**: Quick (1 "go"), Standard (2 touchpoints, default), or Strict (explicit owner CLI gates). |
| **Provider lock-in** | Your plans, decisions, and history stay trapped inside one vendor's app. | Everything lives locally in Markdown + SQLite over open MCP — switch between OpenCode, Claude Code, Codex, or any MCP client anytime. |
| **Catching real bugs** | The same agent grades its own homework. | `builder` writes code and runs checks; a fresh-context `reviewer` silently checks the real diff and output before replying. |

### When *not* to use Ody MCP

- **Throwaway scripts or one-file experiments** — plain chat is faster.
- **Hosted cloud SaaS tracking** — Ody MCP is intentionally local-first (no cloud account, no telemetry, no remote database).
- **Replacing your AI provider** — keep using the model and coding client you prefer; Ody MCP gives it memory, proof, and a board.

## How You Use It Day to Day (No Endless Approving)

For normal features, you do **not** have to sit through *plan → review → approve → build → review → accept*. Ody MCP uses **3 simple flows**:

### 1. Normal feature — Standard lane *(default, only 2 touchpoints)*

```text
/ody/plan billing-alerts
```
Saves **1 lean story** with minimal checkpoints and updates `FEATURE-MAP.json`. It only asks real product/design decisions — no ceremony questions.

```text
/ody/build billing-alerts
```
Requesting `/ody/build` **is** your approval. From there, Ody MCP runs uninterrupted:
1. `builder` implements each eligible checkpoint (using separate git worktrees when independent).
2. `verify_checkpoint` runs your `.ody.toml` commands asynchronously with live progress, stamps the verified commit plus short **Built** and **How** summaries, and auto-syncs the Board, Feature Map, and SQLite Knowledge Graph.
3. `reviewer` checks the real diff and test evidence silently in a fresh context (any blocking bug is fixed and re-verified before replying).
4. You get back **8–10 short lines**: **Built**, **How** (+ key files), **Checks** (real pass/fail + PR link), and **Next**.

### 2. Tiny bugfix or tweak — Quick lane *(1 "go")*

```text
Quick lane: fix the empty-state crash on the settings page
```
Read a 5-line plan in chat → reply **"go"** → get a 6-line verified summary. No story file needed.

### 3. Coming back tomorrow — instant resume

```text
/ody/resume
```
Get a short read-only snapshot: what is **Built**, where you **Stopped at**, and the single **Next** command.

### 4. High-risk changes — Strict lane *(opt-in only)*

For auth, billing, database migrations, or breaking APIs, owner approvals stay explicit CLI commands: `ody-mcp approve-story`, `ody-mcp approve-checkpoint`, and `ody-mcp accept-implementation`.

## Visual Board & CLI

Standard-only projects open to clean, compact tabs (`Pipeline`, `Feature map`, `Story graph`) with a `Show all tabs` toggle, foldable milestones, zoomable inline SVG graphs with visible `Built`/`How` node summaries, live "running checks…" badges during `verify_checkpoint`, and selectable `/ody/build <target>` snippets on planned cards.

[![Ody checkpoint board showing a fictional library project across four status columns](./docs/images/ody-checkpoint-board.png)](./docs/images/ody-checkpoint-board.png)

[![Ody CLI reporting status for the fictional Library Lending project](./docs/images/ody-cli.png)](./docs/images/ody-cli.png)

## Get Started in 3 Steps

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

### Step 1 — Install

```sh
# Install globally as a uv tool (puts the CLI on PATH)
uv tool install --from . ody-mcp

# Or develop straight from this checkout
uv sync --locked

# Or run from a built wheel without installing
uvx --from dist/ody_mcp-0.1.0-py3-none-any.whl ody-mcp --help
```

### Step 2 — Initialize your project and add `.ody.toml`

```sh
ody-mcp init \
  --project /path/to/your-project \
  --state /path/to/engineering.sqlite3 \
  --name "My project"
```

Create `.ody.toml` in your project root so `verify_checkpoint` runs real checks instead of trusting prose:

```toml
[checks]
timeout_seconds = 300
commands = [
  { name = "tests", command = ["uv", "run", "pytest", "-q"] },
  { name = "lint", command = ["uv", "run", "ruff", "check", "src", "tests"] },
]
```

### Step 3 — Connect your AI tool and open the board

```sh
# Start the MCP server (with the live local board alongside it)
ody-mcp serve \
  --project /path/to/your-project \
  --state /path/to/engineering.sqlite3 \
  --profile workflow --board

# Or open the board on its own (add --enable-actions for Approve/Accept buttons)
ody-mcp board --state /path/to/engineering.sqlite3
```

See the [harness setup guide](docs/harnesses.md) for OpenCode registration and generated Claude Code and Codex configs.

<details>
<summary>Under the hood (MCP surface & architecture)</summary>

- **Profiles:** Lean 16-tool `workflow` profile (default for all 3 roles: `lead`, `builder`, `reviewer`) covering Quick, Standard, and Strict lanes; `--profile full` exposes all 40 tools.
- **Modern MCP primitives:** `ToolAnnotations` on all 40 tools, lean output schemas, actionable error recovery hints, async `verify_checkpoint` with `Context.report_progress`, 3 read-only MCP Resources (`ody://project/summary`, `ody://engineering/handoff`, `ody://delivery/overview`), and 4 reusable MCP Prompts (`ody_resume`, `ody_plan`, `ody_build`, `ody_review`).
- **Storage & verification:** Local SQLite schema 22 with WAL mode for smooth concurrent board + agent access. OpenCode is verified end-to-end; local wheel packaging and an isolated `uvx` clean-wheel trial are also verified.

</details>

## Learn more

- [Quick workflow guide](WORKFLOW.md) and [Working with Ody](WORKING-WITH-ODY.md)
- [Agentic standard roadmap](docs/agentic-standard-roadmap.md)
- [Feature delivery playbook](docs/feature-delivery-playbook.md)
- [Harness setup](docs/harnesses.md) and [agents, skills, and permissions](.opencode/README.md)
- [CLI and technical reference](docs/technical-reference.md) and [MCP tool inventory](docs/tool-inventory.md)
- [Migration runbook](docs/migrating-a-project.md) and [roadmap](docs/roadmap-status.md)

## Development

```sh
uv sync --locked
uv run ruff check src tests scripts
python3 scripts/render_harnesses.py --check
uv run pytest -q
```

Released under the [MIT License](LICENSE).
