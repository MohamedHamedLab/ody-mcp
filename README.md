# ody-mcp

Ody MCP is a [Model Context Protocol](https://modelcontextprotocol.io) server for
persistent engineering knowledge. It stores requirements, user stories, behaviors,
architectural decisions and the relationships between them, analyses the impact of
proposed changes, and manages versioned engineering change proposals.

Human approval is deliberately CLI-only. Agents can draft, revise and validate
proposals, but approval and application happen through an interactive command run by
a person.

## Requirements

- Python 3.12+
- [`uv`](https://docs.astral.sh/uv/)

## Build and packaging

The project is packaged with `uv` and the `uv_build` backend. Install the runtime and
development dependencies with:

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

`uv run python -m ody_mcp` is equivalent to `uv run ody-mcp`.

### Database and schema

`init` creates the project identity and metadata (`schema_version = 1`,
`graph_revision = 0`) and then migrates the database to the current schema. Schema
changes are applied only by the explicit `migrate` command; the MCP server never
migrates on startup. If the database schema does not match the version the code
expects, `get_project_summary` and other schema-dependent operations fail with an
error asking you to run `ody-mcp migrate`.

The current schema version is 5. SQLite foreign keys and a five-second busy timeout
are enabled; WAL mode is not enabled.

### MCP client configuration

Add the server to your client configuration (example for Claude Desktop or a similar
client):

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

For interactive inspection:

```bash
npx @modelcontextprotocol/inspector uv run ody-mcp serve \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
```

`serve` checks that the project directory exists and that it matches the
database's recorded `repository_root` before starting the server.

## MCP server and tools

The server uses the official Python SDK (`mcp`; 2.3.0 is the currently locked
version) and `MCPServer` from `mcp.server`, with the stdio transport.

It exposes 14 tools in two groups.

### Knowledge and impact (8 tools)

- `get_project_summary` — project identity, schema version and current graph revision.
- `get_record` — one engineering record, latest or a specified revision.
- `list_records` — paginated browsing, optionally filtered by record kind.
- `search_records` — case-insensitive substring search over current record content.
- `get_record_history` — all recorded revisions of one record in revision order.
- `get_relationships` — incoming and outgoing relationships, current or at a graph revision.
- `get_story` — a user story with its behaviors, requirements, decisions and relationships.
- `analyze_impact` — potentially affected records and relationship paths from one record.

### Proposals (6 tools)

- `draft_change` — records revision 1 of a draft proposal and its intended operations.
- `revise_proposal` — appends a new immutable revision to an existing draft.
- `get_proposal` — retrieves one revision with its digest, base graph revision and any approval.
- `list_proposals` — browses proposals, optionally filtered by status.
- `get_proposal_history` — retrieves a proposal's revision history.
- `validate_proposal` — checks technical applicability and approval eligibility for one revision.

## Proposals and validation

Drafting and revising a proposal never mutate engineering knowledge and never advance
the graph revision. A draft is not agreed knowledge.

Validation runs the proposed operations inside a `BEGIN IMMEDIATE` transaction and
rolls the transaction back, so it changes nothing. It reports structural problems,
stale revisions (the proposal's base graph revision no longer matches the graph),
engineering-integrity issues and unresolved blocking questions.

Validation establishes applicability and approval eligibility. It does not establish
human agreement or authorization.

Proposals are created as `draft` and become `applied` through approval. The domain and
schema also define `withdrawn`, but there is currently no command or tool that reaches
that state.

## Human approval

Approval is available only through the interactive CLI:

```bash
uv run ody-mcp approve \
  --state <db> --proposal <uuid> --revision <n> [--approver <name>]
```

The command previews the exact revision, its digest and its base/current graph
revision, then asks for confirmation (default: cancel). On confirmation it re-reads,
re-verifies and re-executes the proposal atomically in one `BEGIN IMMEDIATE`
transaction, advances the graph revision by one and records the approval.

Approval is at most once per proposal. If the proposal is already applied, the command
reports the existing approval and changes nothing.

### Governance limitations

This is cooperative governance, not an authenticated or isolated security boundary.
The approver name is unverified local input; the confirmation prompt checks human
intent, not identity. Approval of engineering knowledge does not by itself authorize
source-code implementation — that remains a separate human decision.

## Development

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

### Project layout

```
src/ody_mcp/
├── domain/                       # framework-free domain models
│   ├── knowledge.py              # requirement, story, behavior, decision records
│   ├── proposals.py              # proposals, revisions, operations, approvals
│   └── relationships.py          # typed, temporal relationship edges
├── application/
│   ├── queries.py                # record and story reads
│   ├── impact.py                 # relationship-based impact analysis
│   ├── proposal_drafting.py      # draft and revise proposals
│   ├── proposal_queries.py       # proposal reads and listing
│   ├── proposal_workflow.py      # operation validation/application and validator
│   └── proposal_approval.py      # approval preview and atomic approve-and-apply
├── store.py                      # SQLite project identity and schema validation
├── migrations.py                 # sequential schema migrations
├── knowledge_store.py            # revisioned record persistence
├── relationship_store.py         # temporal relationship persistence
├── proposal_store.py             # proposal, revision, digest and approval persistence
├── server.py                     # MCP server factory (build_server) and tools
├── cli.py                        # init / migrate / status / serve / approve
├── models.py                     # storage-facing Pydantic models
└── __main__.py                   # enables python -m ody_mcp
tests/                            # pytest suite, one file per module
```

## Adding tools

Register tools on the server inside `build_server(store)` in `src/ody_mcp/server.py`.
The docstring and type hints become the tool description and input schema. Return a
Pydantic model for structured output.

```python
class EchoResult(BaseModel):
    text: str


def build_server(store: ProjectStore) -> MCPServer:
    server = MCPServer("ody")

    @server.tool()
    def echo(text: str) -> EchoResult:
        """Echo the given text back."""
        return EchoResult(text=text)

    return server
```

The MCP tool catalog is bound when the server process starts. After changing the
server implementation, restart the MCP client or server; tools are not hot-reloaded.
