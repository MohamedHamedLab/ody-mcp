---
name: story-delivery
description: Refine owner requirements into lean delivery maps and execute features in a 2-touchpoint loop with trusted verification and automatic Knowledge Graph sync.
---

# Story delivery

Keep delivery fast, accurate, and visible. **Markdown in `delivery/` is the human-editable source of truth**, and `verify_checkpoint` automatically syncs stories, checkpoints, `Builds on` edges, and short `Built`/`How` summaries into the **SQLite Knowledge Graph** (also runnable anytime with `ody-mcp sync --state <db>`).

## Risk Lanes (2-Touchpoint Default)

- **Quick** (bugfix, copy tweak, small refactor) — 5-line diff plan in chat → owner says "go" → `builder` codes + runs `verify_checkpoint`. No story file needed.
- **Standard *(default for features — 2 touchpoints)***:
  1. **Plan once (`/ody/plan`)** — Save `delivery/<feature>/FEATURE-MAP.json` and **1 story** with minimal checkpoints (avoid splitting unless truly multi-day). Ask only real product/design decisions.
  2. **Build in one shot (`/ody/build`)** — The build request is approval. `builder` codes → `verify_checkpoint` runs `.ody.toml` checks (passing concise `built_summary` and `how_summary` so the board, Feature Map, and SQLite Knowledge Graph auto-update) → silent fresh-context `reviewer` check (auto-fixing blocking bugs) → PR opened/updated. No separate `/ody/approve`, `/ody/review`, or `/ody/accept` pauses.
- **Strict *(opt-in for auth, billing, migrations, breaking APIs)*** — Explicit owner CLI approvals (`ody-mcp approve-story`, `ody-mcp approve-checkpoint`, `ody-mcp accept-implementation`) and mandatory `record_checkpoint_review`.

## Team (3 roles)

- **`lead`** — Reads live state, writes lean plans/feature maps directly under `delivery/`, runs the uninterrupted `/ody/build` loop, and keeps replies short.
- **`builder`** — Implements approved scope (TDD-first, worktrees for independent checkpoints) and runs `verify_checkpoint` with `built_summary` + `how_summary`.
- **`reviewer`** — Fresh-context diff, scope, and bug check against `verify_checkpoint` output (silent internal gate inside `/ody/build`, or `record_checkpoint_review` for Strict work).

## Short Reply Formats (No Essays)

**`/ody/resume` (~8 lines):**
- **Built** — 1 short phrase per completed checkpoint (`Built` + `How`).
- **Stopped at** — exact in-progress checkpoint, blocker, or open PR.
- **Next** — one exact command (do not nag for separate approve/accept on Standard work).

**`/ody/build` (~8–10 lines):**
- **Built** — 1–3 short bullets on *what* changed.
- **How** — 1–3 short phrases naming the key files/flow.
- **Checks** — real `verify_checkpoint` pass/fail result (and PR link).
- **Next** — next checkpoint command or "Done — merge when ready".

**`/ody/plan` / `/ody/start`:**
- **Where you are** — what works today and links to saved files.
- **Decide** — only real product/design decisions blocking the build.
- **Next** — exact `/ody/build <target>` command.

## Optional Owner Tools

- **Manual graph sync:** `ody-mcp sync --state <db> [--project <repo>]`
- **Batch/interactive Markdown review:** `ody-mcp review [--batch]`
- **Local dashboard (actions optional):** `ody-mcp board [--enable-actions]`
- **Strict native CLI (owner only, never run by agents):** `ody-mcp approve-story`, `ody-mcp approve-checkpoint`, `ody-mcp accept-implementation`
