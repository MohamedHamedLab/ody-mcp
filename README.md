# Ody MCP

Ody gives developers a human-led workflow for building with AI. Turn a rough requirement into a user story, plan one small checkpoint at a time, and review the code and test evidence before you accept the result.

Ody keeps the plan, decisions, and evidence with the project so a fresh session can pick up the work. Use the bundled agents, skills, and commands with **OpenCode**, **Claude Code**, or **Codex**.

## Board and CLI

The board groups checkpoints by status. Filter by milestone or story, then open a card to read its plan and result. The CLI shows project status and handles native owner approvals. Both examples use a fictional library project.

[![Ody CLI reporting status for the fictional Library Lending project](./docs/images/ody-cli.png)](./docs/images/ody-cli.png)

[![Ody checkpoint board showing a fictional library project across four status columns](./docs/images/ody-checkpoint-board.png)](./docs/images/ody-checkpoint-board.png)

## Quickstart

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/). From the Ody MCP checkout, initialize a state database for your project.

```sh
uv sync --locked
uv run ody-mcp init \
  --project /path/to/project \
  --state /path/to/engineering.sqlite3 \
  --name "My project"
```

Open the local, read-only board.

```sh
uv run ody-mcp board --state /path/to/engineering.sqlite3
```

To use Ody from your coding agent, register the stdio server with the same project and state paths.

```sh
uv run ody-mcp serve \
  --project /path/to/project \
  --state /path/to/engineering.sqlite3 \
  --profile full --board
```

See the [harness setup guide](docs/harnesses.md) for OpenCode registration and generated Claude Code and Codex configurations. OpenCode has been verified end to end. The generated Claude Code and Codex files have static test coverage.

## A typical workflow

1. **Start from a requirement.** Use `/ody/start` in OpenCode to discuss the behavior, surface open decisions, and draft the story.
2. **Plan and approve one checkpoint.** Define what should work, how the code will deliver it, and what will prove it. The owner approves the exact native story revision and checkpoint plan in the CLI.
3. **Build and review.** Record the exact Git commit, what changed, and which checks ran. Review the result and resolve blocking findings before owner acceptance.
4. **Resume or finish.** Use `/ody/resume` to recover the saved context in a fresh session. Run the story’s end-to-end check before story sign-off.

The board can also display Markdown delivery records. Native acceptance uses an immutable Git candidate and recorded verification.

## Learn more

- [Working with Ody](WORKING-WITH-ODY.md) and the [feature delivery playbook](docs/feature-delivery-playbook.md)
- [Harness setup](docs/harnesses.md) and [agents, skills, and permissions](.opencode/README.md)
- [CLI and technical reference](docs/technical-reference.md) and [MCP tool inventory](docs/tool-inventory.md)
- [Migration runbook](docs/migrating-a-project.md) and [roadmap](docs/roadmap-status.md)

## Development

```sh
uv sync --locked
uv run ruff check src tests scripts
uv run pytest -q
```

No license has been declared for this repository.
