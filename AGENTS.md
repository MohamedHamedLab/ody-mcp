# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project

`ody-mcp` — a Model Context Protocol (MCP) server using the official Python SDK
(`mcp`, `MCPServer`). Python 3.12+, packaged with `uv` and hatchling.

## Commands

```bash
uv sync                # install dependencies (incl. dev group)
uv run pytest          # run tests
uv run ruff check .    # lint
uv run ruff format .   # format
uv run ody-mcp --help  # CLI subcommands: init, migrate, status, serve
uv run ody-mcp init --project <dir> --state <db> [--name <name>]
uv run ody-mcp migrate --state <db>                 # explicit schema upgrade
uv run ody-mcp status --state <db>
uv run ody-mcp serve --project <dir> --state <db>   # stdio; needs an MCP client
```

Always use `uv run` rather than activating a virtualenv. After changing dependencies in
`pyproject.toml`, run `uv lock` (or `uv sync`) and commit the updated `uv.lock`.

## Layout

- `src/ody_mcp/__init__.py` — exports `main` (CLI) and `build_server`; `__version__`.
- `src/ody_mcp/domain/knowledge.py` — `EngineeringRecord` variants (`Requirement`,
  `UserStory`, `Behavior`, `Decision`) and the `KnowledgeRecord` union.
- `src/ody_mcp/domain/relationships.py` — `Relationship` / `RelationshipKind` edges with
  allowed source/target type rules.
- `src/ody_mcp/cli.py` — argparse entrypoint (`init`, `migrate`, `status`, `serve`).
- `src/ody_mcp/server.py` — `build_server(store)` factory and `@server.tool()` definitions.
- `src/ody_mcp/store.py` — SQLite persistence (`ProjectStore`) and schema validation.
- `src/ody_mcp/migrations.py` — sequential schema migrations (`CURRENT_SCHEMA_VERSION`).
- `src/ody_mcp/knowledge_store.py` — revisioned engineering record persistence.
- `src/ody_mcp/relationship_store.py` — temporal relationship persistence and cycle checks.
- `src/ody_mcp/models.py` — Pydantic models (`ProjectIdentity`, `ProjectSummary`).
- `src/ody_mcp/__main__.py` — enables `python -m ody_mcp`.
- `tests/` — pytest suite; one file per module (`test_<module>.py`).

## Reusable Agents and Skills

This repository is the authoritative source for Ody's
reusable engineering agents and skills.

Maintain reusable definitions in:

- `.opencode/agents/`
- `.opencode/skills/`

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

## Conventions

- Schema changes get a new numbered migration in `migrations.py`; never rewrite v1
  DDL in place. Migrations run explicitly via `ody-mcp migrate`, not on server startup.
- A migration changes `schema_version`, not `graph_revision` — only knowledge writes
  increment the graph revision.
- Keep `domain/` framework-free: no SQLite, MCP, CLI, or filesystem imports there.
- Add tools inside `build_server()` in `server.py` with full type hints and a one-line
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
