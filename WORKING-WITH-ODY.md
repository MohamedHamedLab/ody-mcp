# Working with Ody

Choose the lightest **risk lane**:
- **Quick** (bugfix, copy tweak, small refactor): 5-line diff plan → owner "go" → `builder` implements and runs `verify_checkpoint`.
- **Standard** *(default — 2 touchpoints)*: `/ody/plan` once → `/ody/build` runs build, `.ody.toml` checks (`verify_checkpoint`), silent fresh-context `reviewer`, and auto-syncs `Built`/`How` summaries to the board, Feature Map, and SQLite Knowledge Graph.
- **Strict** *(opt-in for auth, billing, migrations, breaking API)*: explicit owner CLI approvals plus mandatory `reviewer` pass.

## Everyday loop (3 commands)

1. `/ody/resume` — short live snapshot (**Built**, **Stopped at**, **Next**).
2. `/ody/plan <feature>` — updates `FEATURE-MAP.json` and 1 lean story with minimal checkpoints.
3. `/ody/build <target>` — runs the entire build → verify → silent review → graph sync loop uninterrupted and replies with **Built / How / Checks / Next**.

## Optional owner tools

```sh
ody-mcp sync --state <db> [--project <repo>]
ody-mcp review --batch
ody-mcp board --enable-actions
ody-mcp approve-story --state <db> --story <id> --revision <n>
ody-mcp approve-checkpoint --state <db> --checkpoint <id>
ody-mcp accept-implementation --state <db> --candidate <id> --checkpoint <id>
```

Use `/ody/resume` or the local board to recover progress in a fresh chat.
Standard-only projects open to compact tabs (`Pipeline`, `Feature map`,
`Story graph`) with a `Show all tabs` toggle, live "running checks…" indicators,
foldable milestones, zoomable SVG graphs with visible `Built`/`How` node
summaries, and selectable `/ody/build <target>` snippets on planned cards.
