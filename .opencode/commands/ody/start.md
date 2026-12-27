---
description: "<requirement file or text> — Map a feature and draft minimal checkpoints"
agent: lead
---

Use story-delivery. Read the owner's input, `get_engineering_handoff`, and relevant delivery Markdown, then inspect affected code and tests.

Pick the lightest **Risk Lane**:
- **Quick** (bugfix, copy tweak, small refactor) — Propose a 5-line diff plan + check command in chat; skip story files unless requested.
- **Standard** *(default)* — Save `delivery/<feature>/FEATURE-MAP.json` and **1 story** with minimal checkpoints in one pass (avoid over-splitting).
- **Strict** *(opt-in for auth, billing, migrations, breaking APIs)* — Also draft native stories via `save_delivery_story` for owner CLI approval.

For new requirements, resolve the feature slug with `ody-mcp feature-context` (use `--new` for a new slug). Ask only real product/design decisions. End with **Where you are**, **Decide**, and **Next** (the exact `/ody/build <target>` command).

$ARGUMENTS
