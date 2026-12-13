---
description: "<story, checkpoint, or change> — Prepare a feature-oriented PR and its evidence"
agent: product-orchestrator
---

Use the story-delivery skill. Resolve what the PR delivers, its intended base,
actual diff, and evidence for the reviewed commit. Use the repository PR
template and the skill's PR writing guidance. Use repository labels that exist
and fit the change. Open the PR only when the owner asks.

For a story sign-off PR, verify the end-to-end check and recorded checkpoint
acceptance first. For checkpoint and tooling reviews, show the actual scope,
dependencies, and readiness. Preserve the distinction between opening a
review, owner acceptance, and merge authorization.

Write a scannable walkthrough. Use one concrete example throughout.
Lead each step with what the user sees or what the system achieves.
Put each idea in its own short bullet and name files and functions where
they explain the behavior. In verification, summarize what passed on the
current head, link the evidence, and say which owner walkthrough is pending.
Keep full test inventories and logs in the checkpoint. Before publishing,
read top to bottom and split any bullet that covers several different steps.

Before publishing, save the exact PR body to a file and have the Engineering
Lead run `python3 -B scripts/check-pr-format.py <body-file>`. In a consumer
checkout without a repo-local checker, use the same script from the installed
Ody checkout. Fix format errors and check the same file again, then use it as
the PR body. Review technical claims against the diff and recorded evidence.

$ARGUMENTS
