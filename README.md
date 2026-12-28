<div align="center">

# Ody MCP

**The local memory, real test verifier, and live board for any AI coding agent.**

Ody MCP works **with** the AI coding tool you already use — OpenCode, Claude Code, Codex, or any MCP client.<br>
Your AI stops forgetting context between chats, stops claiming broken tests passed, and stops burying progress in chat scrollback.

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-158055)](LICENSE)
[![Local-first SQLite](https://img.shields.io/badge/storage-SQLite%20WAL-0F766E)](docs/technical-reference.md)
[![MCP stdio](https://img.shields.io/badge/protocol-MCP%20stdio-2563EB)](docs/tool-inventory.md)
[![Clients](https://img.shields.io/badge/clients-OpenCode%20%7C%20Claude%20Code%20%7C%20Codex-6D28D9)](docs/harnesses.md)

[Why Ody](#why-ody-mcp) · [How It Works](#how-it-works) · [Board](#live-board--cli) · [Quickstart](#quickstart) · [Docs](#documentation)

</div>

---

## Why Ody MCP?

Modern AI coding tools write code quickly inside a single chat — and lose track the moment a project spans days, features, or multiple chats. Ody MCP adds the missing engineering layer locally, without replacing your model or IDE.

| | Plain AI Chat / Provider Agent | Your AI + Ody MCP |
| --- | --- | --- |
| **Cross-chat memory** | Re-explain your project every new session. | Type `/ody/resume` (or *"what's next?"*) for an instant snapshot from saved records and SQLite. |
| **Real test proof** | The AI claims *"all tests pass!"* even after skipping checks. | `verify_checkpoint` runs real `.ody.toml` commands (`shell=False`), records exit codes and SHA-256 digests, and refuses dirty trees. |
| **Live visual board** | Status is buried hundreds of messages up. | Local Kanban board, Feature Map, and zoomable SVG Story & Knowledge Graphs update automatically. |
| **No approval fatigue** | Either click approve on every edit or let agents run blind. | The agent picks the lightest lane automatically — Quick (1 *"go"*), Standard (2 touchpoints), or Strict (opt-in CLI gates). |
| **Zero vendor lock-in** | Plans and history stay trapped inside one provider's app. | Everything lives locally in Markdown + SQLite over open MCP — switch clients anytime. |
| **Independent review** | The same agent grades its own homework. | `builder` codes and runs checks; a fresh-context `reviewer` audits the real diff and test output silently. |

> **When plain chat is better:** Throwaway scripts, one-file experiments, or teams looking for a hosted cloud SaaS tracker. Ody MCP is intentionally local-first — no accounts, no telemetry, no remote server.

---

## How It Works

You never have to memorize file paths, story IDs, or lane names. Type plain English or three short commands — `lead` finds where you left off automatically.

| You type | What happens |
| --- | --- |
| `/ody/resume` *(or "what's next?")* | Returns an 8-line live snapshot: **Built**, **Stopped at**, and one simple **Next** step. |
| `/ody/plan` *(or "plan \<feature\>")* | Finds the next unplanned item from your `delivery/` docs, saves 1 lean story + minimal checkpoints, and asks only real design decisions. |
| `/ody/build` *(or just "go")* | Builds, runs real `.ody.toml` checks with live progress, silently reviews & fixes bugs, auto-updates the Board & Knowledge Graph, opens/updates a PR, and replies in ~8 lines. |

### Automatic risk lanes

`lead` picks the lightest lane for each task automatically so you only see heavy gates when risk actually calls for them:

| Lane | Used for | What you do |
| --- | --- | --- |
| **Quick** | Bugfixes, copy tweaks, small remaining tasks | Read a 5-line plan → reply **"go"** → get a verified summary. |
| **Standard** *(default)* | Normal features and milestones | `/ody/plan` once → `/ody/build` runs everything → merge PR. |
| **Strict** *(opt-in)* | Auth, billing, DB migrations, breaking APIs | Explicit owner CLI gates (`approve-story`, `approve-checkpoint`, `accept-implementation`). |

---

## Live Board & CLI

- **Clean by default:** Compact tabs (`Pipeline`, `Feature map`, `Story graph`) with a `Show all tabs` toggle for `Delivery files` and `Stories`.
- **Easy to scan:** Foldable milestones, zoomable inline SVG Delivery & Knowledge Graphs with visible `Built` / `How` node summaries, and live *"Running checks…"* badges while `verify_checkpoint` runs.
- **One-second handoff:** Selectable `/ody/build <target>` snippets on planned cards and optional session-token-protected Approve/Accept buttons (`--enable-actions`).

[![Ody checkpoint board showing four status columns](./docs/images/ody-checkpoint-board.png)](./docs/images/ody-checkpoint-board.png)

[![Ody CLI reporting project status](./docs/images/ody-cli.png)](./docs/images/ody-cli.png)

---

## Quickstart

Requires **Python 3.12+** and **[uv](https://docs.astral.sh/uv/)**.

### 1. Install

```sh
# Install globally as a uv tool (puts the CLI on PATH)
uv tool install --from . ody-mcp

# Or develop straight from this checkout
uv sync --locked
```

### 2. Initialize your project & add `.ody.toml`

```sh
ody-mcp init \
  --project /path/to/your-project \
  --state /path/to/engineering.sqlite3 \
  --name "My project"
```

Add `.ody.toml` in your project root so `verify_checkpoint` runs your real checks:

```toml
[checks]
timeout_seconds = 300
commands = [
  { name = "tests", command = ["uv", "run", "pytest", "-q"] },
  { name = "lint", command = ["uv", "run", "ruff", "check", "src", "tests"] },
]
```

### 3. Connect your AI tool & open the board

```sh
# Serve MCP over stdio alongside the live local board
ody-mcp serve \
  --project /path/to/your-project \
  --state /path/to/engineering.sqlite3 \
  --profile workflow --board

# Or launch the board standalone (add --enable-actions for Approve/Accept buttons)
ody-mcp board --state /path/to/engineering.sqlite3
```

See the [harness setup guide](docs/harnesses.md) for OpenCode registration and generated Claude Code and Codex configs.

<details>
<summary><strong>Under the hood — architecture & MCP surface</strong></summary>

- **Profiles:** Default 16-tool `workflow` profile shared by `lead`, `builder`, and `reviewer` across Quick, Standard, and Strict lanes; `--profile full` exposes all 40 tools.
- **MCP primitives:** `ToolAnnotations` on all 40 tools, lean output schemas (71–87% smaller than auto-generated Pydantic schemas), actionable recovery hints on failures, async `verify_checkpoint` with `Context.report_progress`, 3 read-only resources (`ody://project/summary`, `ody://engineering/handoff`, `ody://delivery/overview`), and 4 prompts (`ody_resume`, `ody_plan`, `ody_build`, `ody_review`).
- **Storage & verification:** Local SQLite schema 22 with WAL mode for smooth concurrent board + agent access. OpenCode is verified end-to-end; local wheel packaging (`uv build`) and an isolated `uvx` clean-wheel trial are also verified.

</details>

---

## Documentation

| Guide | What it covers |
| --- | --- |
| [WORKFLOW.md](WORKFLOW.md) · [WORKING-WITH-ODY.md](WORKING-WITH-ODY.md) | Day-to-day flows, risk lanes, and owner commands |
| [Harness setup](docs/harnesses.md) · [Agents & skills](.opencode/README.md) | OpenCode, Claude Code, and Codex setup and permissions |
| [MCP tool inventory](docs/tool-inventory.md) · [Technical reference](docs/technical-reference.md) | All 40 tools, annotations, resources, prompts, and CLI flags |
| [Agentic standard roadmap](docs/agentic-standard-roadmap.md) · [Roadmap status](docs/roadmap-status.md) | Completed upgrades, observed evidence, and open items |
| [Feature delivery playbook](docs/feature-delivery-playbook.md) · [Migration runbook](docs/migrating-a-project.md) | Larger milestones, backups, and schema upgrades |

---

## Development

```sh
uv sync --locked
uv run ruff check src tests scripts
python3 scripts/render_harnesses.py --check
uv run pytest -q
```

<div align="center">

Released under the [MIT License](LICENSE).

</div>
