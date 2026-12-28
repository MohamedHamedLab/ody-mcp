---
description: "[target] — Short live snapshot of where you stopped and what's next (no arguments needed)"
agent: lead
---

Use story-delivery. Read `get_markdown_delivery`, `get_story_build_readiness`, and `get_engineering_handoff` (plus `ody-mcp feature-context` if given `feature <slug>`). Also check any roadmap or board file under `delivery/` (such as `delivery/PROGRESS.md` or `delivery/**/BOARD.md`) when work is tracked there. Prefer recorded checkpoint results over older outlines and respect explicit holds.

Keep this reply **read-only and ~8 short lines max** — no essays, no long paths the user has to copy, and no nagging for separate approve, accept, or progress-update steps on Standard work:

- **Built** — 1 short phrase per completed checkpoint using its saved `Built` and `How` summary (plus commit SHA when present).
- **Stopped at** — exact current in-progress checkpoint, pending task, blocker, or open PR (in plain words).
- **Next** — one simple action the owner can just type:
  - Small remaining task → `Reply "go" to finish <short task name>`
  - Unplanned / next roadmap item → `/ody/plan` (or `Say "continue"`)
  - Planned or ready (Standard) → `/ody/build`
  - Open PR ready to merge → PR link + next `/ody/build` if independent
  - `Strict` work awaiting owner gate → exact CLI command (`ody-mcp approve-story`, `ody-mcp approve-checkpoint`, or `ody-mcp accept-implementation`)

$ARGUMENTS
