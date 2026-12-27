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
  <img alt="MCP tools: 40" src="https://img.shields.io/badge/MCP_tools-40-informational">
  <img alt="Workflow profile: 16 tools" src="https://img.shields.io/badge/workflow_profile-16_tools-teal">
  <img alt="Resources: 3" src="https://img.shields.io/badge/MCP_resources-3-blue">
  <img alt="Prompts: 4" src="https://img.shields.io/badge/MCP_prompts-4-indigo">
  <img alt="Schema 22" src="https://img.shields.io/badge/schema-22-purple">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Local stdio" src="https://img.shields.io/badge/transport-stdio-lightgrey">
  <img alt="OpenCode" src="https://img.shields.io/badge/OpenCode-supported-blueviolet">
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude_Code-supported-blueviolet">
  <img alt="Codex" src="https://img.shields.io/badge/Codex-supported-blueviolet">
</p>

## Board and CLI

The board groups checkpoints by status. Filter by milestone or story, then open a card to read its plan and result. The CLI shows project status and handles native owner approvals. Both examples use a fictional library project.

[![Ody CLI reporting status for the fictional Library Lending project](./docs/images/ody-cli.png)](./docs/images/ody-cli.png)

[![Ody checkpoint board showing a fictional library project across four status columns](./docs/images/ody-checkpoint-board.png)](./docs/images/ody-checkpoint-board.png)

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/). Install the CLI cleanly from the checkout or a built wheel, or run directly with `uv run`:

```sh
# Option A: install globally as a uv tool (puts the CLI on PATH)
uv tool install --from . ody-mcp

# Option B: run straight from a wheel without installing
uvx --from dist/ody_mcp-0.1.0-py3-none-any.whl ody-mcp --help

# Option C: develop from the checkout
uv sync --locked
```

Initialize a state database for your project:

```sh
uv run ody-mcp init \
  --project /path/to/project \
  --state /path/to/engineering.sqlite3 \
  --name "My project"
```

Open the local board (read-only by default, or add `--enable-actions` for session-token-protected Approve/Accept buttons). Standard-only projects open to compact tabs (`Pipeline`, `Feature map`, `Story graph`) with a `Show all tabs` toggle, live "running checks…" indicators, foldable milestones, zoomable inline SVG Delivery & Knowledge Graphs with visible `Built`/`How` node summaries, and selectable `/ody/build <target>` commands on planned cards.

```sh
uv run ody-mcp board --state /path/to/engineering.sqlite3
uv run ody-mcp board --state /path/to/engineering.sqlite3 --enable-actions
```

To use Ody from your coding agent, register the stdio server with the lean `workflow` profile (16 tools covering Quick, Standard, and Strict lanes; use `--profile full` for all 40 tools). All 40 tools carry MCP `ToolAnnotations`, lean output schemas, and actionable error recovery hints; the server also exposes 3 read-only MCP Resources (`ody://project/summary`, `ody://engineering/handoff`, `ody://delivery/overview`) and 4 reusable MCP Prompts (`ody_resume`, `ody_plan`, `ody_build`, `ody_review`).

```sh
uv run ody-mcp serve \
  --project /path/to/project \
  --state /path/to/engineering.sqlite3 \
  --profile workflow --board
```

Configure trusted checks once in `.ody.toml` so `verify_checkpoint` runs real commands asynchronously (`shell=False`) with live MCP progress updates, records exit codes and SHA-256 output digests, and updates the board and SQLite Knowledge Graph (using WAL mode for smooth concurrent reads and writes).

See the [harness setup guide](docs/harnesses.md) for OpenCode registration and generated Claude Code and Codex configurations (3 roles: `lead`, `builder`, `reviewer`, all aligned to the `workflow` profile). OpenCode has been verified end to end. Local wheel packaging and an isolated `uvx` clean-wheel trial are also verified.

## A typical workflow

Choose the lightest **risk lane**: **Quick** (bugfix/copy: 5-line diff plan → owner "go" → build + `verify_checkpoint`), **Standard** *(default — 2 touchpoints)* (plan once with `/ody/plan` → run `/ody/build` which builds, verifies via `.ody.toml`, runs a silent fresh-context `reviewer` check, records short `Built`/`How` phrases, and auto-syncs the SQLite Knowledge Graph), or **Strict** *(opt-in for auth/billing/migrations)* (explicit CLI approvals and mandatory `record_checkpoint_review`).

1. **Resume where you stopped.** Run `/ody/resume` for a short live snapshot (**Built**, **Stopped at**, **Next**).
2. **Plan once.** Use `/ody/plan <feature>` to update `FEATURE-MAP.json` and save 1 lean story with minimal checkpoints.
3. **Build in one shot.** Run `/ody/build <target>`. `builder` codes and runs `verify_checkpoint` (auto-updating the board, Feature Map, and SQLite Knowledge Graph — also runnable anytime via `ody-mcp sync --state <db>`). `reviewer` runs silently before handing back a short **Built / How / Checks / Next** summary.

The board displays Markdown delivery records, Feature Maps, and native Knowledge Graph records. Native acceptance uses an immutable Git candidate and recorded verification.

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
