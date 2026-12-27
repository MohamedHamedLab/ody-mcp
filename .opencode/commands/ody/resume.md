---
description: "[milestone, story, or checkpoint] — Short live snapshot of where you stopped and what's next"
agent: lead
---

Use story-delivery. Read `get_markdown_delivery`, `get_story_build_readiness`, and `get_engineering_handoff` (plus `ody-mcp feature-context` if given `feature <slug>`). Prefer recorded checkpoint results over older outlines and respect explicit holds.

Keep this reply **read-only and ~8 short lines max** — no essays and no nagging for separate approve, accept, or progress-update steps on Standard work:

- **Built** — 1 short phrase per completed checkpoint using its saved `Built` and `How` summary (plus commit SHA when present).
- **Stopped at** — exact current in-progress checkpoint, blocker, or open PR.
- **Next** — one exact command on its own line:
  - Outline / unplanned → `/ody/plan <target>`
  - Planned or ready (Standard) → `/ody/build <target>`
  - Open PR ready to merge → PR link + next `/ody/build <next>` if independent
  - `Strict` work awaiting owner gate → exact CLI command (`ody-mcp approve-story`, `ody-mcp approve-checkpoint`, or `ody-mcp accept-implementation`)

$ARGUMENTS
