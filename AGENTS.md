# Ody MCP agent guide

## Project

Ody turns requirements into native stories and reviewable checkpoints. The
graph records relationships and the delivery ledger records exact plans,
Git candidates, verification, review and owner acceptance.

## Working with the owner

- Use the story-delivery skill for new stories and checkpoints.
- Read the current requirement, relevant accepted records, code and tests.
- Use the consumer project's templates and architecture instructions when
  available. Keep reusable agents independent of consumer-specific decisions.
- Put the behavior and testable outcome first. Group files and functions by
  their responsibility. Explain the exact evidence and effect of any finding.
- Keep drafts distinct from accepted records. Never infer implementation
  approval or acceptance from a request to discuss, prepare or review.

## Approval boundaries

The owner runs interactive review, story and checkpoint approval, and candidate
acceptance. Agents may prepare drafts and run trusted checks via `.ody.toml`
(`verify_checkpoint`). Three roles ship in `.opencode/agents/`: `lead` (primary), `builder`
(subagent), and `reviewer` (subagent), all aligned to the 16-tool `workflow`
profile (`implementer` and `reviewer` profiles remain available for granular
tool access).

```sh
uv run ody-mcp review --batch
uv run ody-mcp board --enable-actions
uv run ody-mcp approve-story --state <db> --story <id> --revision <n>
uv run ody-mcp approve-checkpoint --state <db> --checkpoint <id>
uv run ody-mcp accept-implementation --state <db> --candidate <id> --checkpoint <id>
```

Historical records and legacy contract evidence remain available for upgrades
and provenance. Use temporary databases to test migrations. Preserve the
consumer's active records and project configuration.

## Harness support

`.opencode/` is the canonical authoring surface; `.opencode/agents/`,
`.opencode/skills/` and `.opencode/commands/ody/` are the source of truth.
Generated harness layouts are `.claude/agents/` for Claude Code and
`.codex/agents/` for Codex. Skills are copied to `.claude/skills/` and
`.agents/skills/`. Commands use `/ody/start` in OpenCode, `/ody-start` in
Claude Code, and the `ody-start` skill in Codex; generated commands do not
bind to the orchestrator. Never hand-edit generated files. Regenerate with:

```sh
python scripts/render_harnesses.py --write
python scripts/render_harnesses.py --check
```

Generated configs are convenience wrappers, not security boundaries. Owner
approvals remain CLI-only in every harness; enforcement varies (OpenCode
policies and the Claude settings deny list are stronger than Codex's
instruction-only rule), and no generated config records a decision for the
owner.

## Verification

```sh
uv sync --locked
uv run ruff check src tests scripts
uv run pytest -q
```

Use Python 3.12 or later. Keep the tool manifest, CLI documentation and
OpenCode permissions aligned when changing public commands.
