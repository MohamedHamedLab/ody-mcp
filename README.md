# ody-mcp

A [Model Context Protocol](https://modelcontextprotocol.io) server built with the official
Python SDK (`mcp`) and managed with [`uv`](https://docs.astral.sh/uv/).

## Requirements

- Python 3.12+
- uv

## Setup

```bash
uv sync
```

## Usage

All commands are subcommands of `ody-mcp`:

```bash
# 1. Create the project database (safe to re-run; verifies identity)
uv run ody-mcp init \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3" \
  --name "ODyseAI"

# 2. Upgrade an existing database (explicit; never runs on server startup)
uv run ody-mcp migrate --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"

# 3. Inspect it
uv run ody-mcp status --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"

# 4. Serve it over MCP (stdio) — needs a client, not a bare terminal
uv run ody-mcp serve \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
```

Interactive testing:

```bash
npx @modelcontextprotocol/inspector uv run ody-mcp serve \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
```

`uv run python -m ody_mcp` is equivalent to `uv run ody-mcp`.

## Use with an MCP client

Add to your client configuration (example for Claude Desktop / similar):

```json
{
  "mcpServers": {
    "ody": {
      "command": "uv",
      "args": [
        "run", "--directory", "/absolute/path/to/ody-mcp",
        "ody-mcp", "serve",
        "--project", "/absolute/path/to/odyseai",
        "--state", "/absolute/path/to/engineering.sqlite3"
      ]
    }
  }
}
```

## Development

```bash
uv run pytest     # tests
uv run ruff check .
uv run ruff format .
```

### Project layout

```
src/ody_mcp/
├── domain/       # pure domain models (knowledge items, relationships)
├── cli.py        # init / status / serve
├── server.py     # MCP tools (build_server)
├── store.py      # SQLite persistence
└── models.py     # storage-facing models
tests/
```

## Domain model

`knowledge.py` defines immutable engineering records — `Requirement`, `UserStory`,
`Behavior`, `Decision` — all sharing `id`, `revision`, `title`, and a `kind` discriminator.
`relationships.py` defines directed, immutable edges between records, enforcing which
source/target `RecordKind` pairs each `RelationshipKind` allows. `StoredRelationship`
adds persistence metadata (`introduced_at_revision`, `retired_at_revision`).
`RelationshipStore` persists them temporally and rejects dependency cycles. The domain
package has no persistence or transport dependencies.

```python
from uuid import uuid4

from ody_mcp.domain.knowledge import RecordKind, Requirement, RequirementKind, UserStory
from ody_mcp.domain.relationships import (
    RecordReference,
    Relationship,
    RelationshipKind,
)

requirement = Requirement(
    id=uuid4(),
    revision=1,
    title="Persist project state",
    requirement_kind=RequirementKind.FUNCTIONAL,
    statement="Project state survives restarts.",
)
story = UserStory(
    id=uuid4(),
    revision=1,
    title="Initialize project",
    actor="developer",
    need="create the database",
    benefit="work can be tracked",
)

edge = Relationship(
    id=uuid4(),
    source=RecordReference(id=story.id, kind=RecordKind.STORY),
    target=RecordReference(id=requirement.id, kind=RecordKind.REQUIREMENT),
    kind=RelationshipKind.SATISFIES,
)
```

## Adding tools

Register tools on the server inside `build_server()` in `src/ody_mcp/server.py`. The
docstring and type hints become the tool description and input schema. Return a
Pydantic model for structured output.

```python
class EchoResult(BaseModel):
    text: str


def build_server() -> MCPServer:
    server = MCPServer("ody")

    @server.tool()
    def echo(text: str) -> EchoResult:
        """Echo the given text back."""
        return EchoResult(text=text)

    return server
```
