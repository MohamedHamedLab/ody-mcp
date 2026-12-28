---
description: "<checkpoint> — Show readiness and the owner's acceptance action"
agent: lead
---

Use story-delivery. Keep this preview read-only. Show whether the reviewed candidate is ready, naming any blocking condition first.

When eligible, surface the owner's acceptance option (never run owner-only commands as an agent):
- **Markdown:** `ody-mcp review` or `ody-mcp board --enable-actions`
- **Strict native:** `ody-mcp accept-implementation --state <db> --candidate <id> --checkpoint <id>`

$ARGUMENTS
