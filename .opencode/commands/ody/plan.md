---
description: "[target] — Plan the next feature or requirement (no file paths needed)"
agent: lead
---

Use story-delivery. Read saved state with `get_markdown_delivery` and `get_story_build_readiness`, plus any roadmap/board file under `delivery/` (such as `delivery/PROGRESS.md` or `delivery/**/BOARD.md`).

- **No argument or `"next"`?** Automatically pick up the next unplanned item from `delivery/` and locate its requirement docs yourself — never ask the owner to paste file paths.
- Default to **1 story and minimal checkpoints** under `delivery/<feature>/` — do not split a single feature into multiple stories unless truly multi-day.
- Update `FEATURE-MAP.json` so every journey step links to its checkpoint work.
- Ask **only** real product/design decisions that block building; skip ceremony questions.
- End in short bullets: **Where you are**, **Decide** (if anything is open), and **Next** (simply `/ody/build` — no separate approve step or path copying needed for Standard work).

$ARGUMENTS
