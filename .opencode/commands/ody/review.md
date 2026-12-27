---
description: "<checkpoint> — Run fresh-context review of diff, scope, and trusted checks"
agent: lead
---

Use story-delivery. Delegate to `reviewer` in a fresh context against the exact commit/PR diff, acceptance criteria, path scope, and `verify_checkpoint` output. For native candidates, record the review and findings in one call with `record_checkpoint_review`.

Return blocking findings first (with file/line and fix guidance), then non-blocking notes. Link or offer `/ody/pr <checkpoint>` when a verified code checkpoint needs a PR. Owner acceptance happens separately via `ody-mcp review`, `ody-mcp board --enable-actions`, or `ody-mcp accept-implementation`.

$ARGUMENTS
