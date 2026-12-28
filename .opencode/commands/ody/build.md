---
description: "[target] — Build, verify, review, and auto-sync in one shot (defaults to current planned item)"
agent: lead
---

Use story-delivery. If no target is given (or the owner uses a short plain-English name like `"continue"`), automatically resolve the current ready/planned checkpoint, story, or remaining task from `delivery/` (including `BOARD.md` / `PROGRESS.md` / `FEATURE-MAP.json`) — never ask the owner for file paths or lane names.

Pick the **Risk Lane** automatically:
- **Quick** — Build with `builder`, run `verify_checkpoint`, run a quick silent `reviewer` bug check if non-trivial, and reply in ~6 short lines.
- **Strict** *(opt-in for auth, billing, migrations, breaking APIs)* — Confirm owner CLI approval and contract freshness first, then delegate to `builder`, verify with `verify_checkpoint`, and review with `reviewer` (`record_checkpoint_review`).
- **Standard *(default — 1 uninterrupted run)***:
  1. **Build request = approval.** Do NOT stop to ask for separate `/ody/approve`, `/ody/review`, or `/ody/accept` unless the owner marked this work `Strict` or a real product decision is unresolved.
  2. **Build & verify.** Delegate to `builder` (separate worktrees for independent checkpoints). Have `builder` commit and run `verify_checkpoint` with concise 1-phrase `built_summary` ("what changed") and `how_summary` ("how it works + key files") so `.ody.toml` checks run, Markdown `## Result` updates, and the SQLite Knowledge Graph auto-syncs.
  3. **Silent review.** Run `reviewer` in a fresh context against the diff and `verify_checkpoint` output. If `reviewer` finds a blocking bug, have `builder` fix it and re-verify before replying.
  4. **Publish or reuse PR.** Open/update the PR for verified code checkpoints (unless local-only). Stack dependent PRs when needed.
  5. **Keep going.** Continue through all eligible checkpoints in the story/feature without pausing between them.

Reply in **8–10 short lines max**:
- **Built** — 1–3 short phrases (what changed)
- **How** — 1–3 short phrases + key files
- **Checks** — real `verify_checkpoint` pass/fail result (and PR link if opened)
- **Next** — one simple next command (or `"Done — merge when ready"`)

$ARGUMENTS
