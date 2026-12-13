---
description: "[milestone, story, or checkpoint] — See where you are and what to type next"
agent: product-orchestrator
---

Use story-delivery. For named work such as `sam`, read `delivery/PROGRESS.md`
if present and follow its link to the current checkpoint. Read that checkpoint's
status and result before you recommend an action. Use `get_markdown_delivery`
to locate named Markdown records when needed. For an explicit native story ID
or a saved native link, read the native record. With no target, inspect the
active story or progress record.

Prefer the checkpoint's recorded result over an older story outline when both
describe the same work. Finish the current pending review or decision before
recommending later work. A checkpoint on hold stays out of the next action
until the hold is lifted in the saved record. If the current state cannot be
established, name the missing fact. Use the feature map when it explains the
next user outcome.

Use these four Markdown headings, in this order. Put a blank line after each
heading. Keep the checkpoint status, behavior, and evidence in their own
sections so the owner can scan the reply.

### Where you are

One sentence. Name the current checkpoint, link its saved record, and state
the current stage in plain English. Report sign-off only if the owner recorded
it.

### What’s working

Use separate bullets for the main behaviors. Start with what happens when the
user or backend does something, and say what can be tried now. If work is
still planned, say so and describe the expected result.

### What we verified

Use short bullets for what the evidence actually proves and what still needs
checking. Lead with the behavior verified. Say whether verification used a test double, real infrastructure,
or an end-to-end walkthrough when the distinction matters. Keep routine
counts, dates, file inventories, line counts, and hashes in the saved record. Include a
detail here when it affects the current decision or the owner asks for it.

### Next

Give one immediate action and explain what it does. For an Ody action, always
put the full command with the actual checkpoint path or ID on its own line.

Use the actual delivery state. For an outline, point to `/ody/plan`. For a
saved plan awaiting approval, point to `/ody/approve` with the exact target,
or the interactive owner command for native work. For approved work that is
ready to start, point to `/ody/build`. If an implementation needs review,
point to `/ody/review`. When a Markdown result has been reviewed, use the
read-only `/ody/accept <checkpoint>` readiness check if acceptance is pending
and readiness has not been established. Use the saved Markdown path as the
command argument so the owner can copy it directly. If the exact Markdown result is ready
for acceptance, show the explicit owner acceptance command. For a ready native
result, use its interactive owner command. If a PR already exists, use its
current status and name the action that actually remains. Follow saved holds and
prerequisites. Keep this command read-only.

Before replying, check the four headings, remove routine implementation
counts, and make sure the next Ody command includes the resolved target.

$ARGUMENTS
