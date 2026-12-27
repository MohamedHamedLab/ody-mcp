---
description: "<story or checkpoint> — Preview the exact saved plan for owner approval"
agent: lead
---

Use story-delivery. Identify the saved revision or Markdown plan digests (`get_story_build_readiness`), expected result, scope, and checks. Keep approval and build separate.

Offer the owner's preferred one-step approval path (never run owner-only commands as an agent):
- **Interactive / batch CLI (Markdown):** `ody-mcp review` or `ody-mcp review --batch`
- **Local board (Markdown):** `ody-mcp board --enable-actions`
- **Strict native CLI:** `ody-mcp approve-story --state <db> --story <id> --revision <n>` and `ody-mcp approve-checkpoint --state <db> --checkpoint <id>`

For explicit Markdown batch approval in chat (`I approve this batch`), re-run `story-build-readiness`, compare digests with the reviewed list, and record **Batch approval** and **Approved plan digest** under each included checkpoint's `## Result`.

$ARGUMENTS
