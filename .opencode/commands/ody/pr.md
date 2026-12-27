---
description: "<story, checkpoint, or change> — Prepare a feature-oriented PR and its evidence"
agent: lead
---

Use the story-delivery skill. Resolve what the PR delivers, its intended base,
actual diff, and evidence for the reviewed commit. Use the repository PR
template and the skill's PR writing guidance. Use repository labels that exist
and fit the change. Open the PR only when the owner asks.

For a checkpoint review PR, verify the branch head matches the reviewed
candidate and show the scope, checks, dependencies, and review limitations.
Open or reuse the PR while owner acceptance is pending so the owner can review
the actual diff and give feedback there. For story sign-off, verify the
end-to-end result and recorded checkpoint acceptance. Record owner acceptance
and merge authorization as separate explicit decisions.

Follow the compact PR format in story-delivery. Start verification with the
steps the reviewer can try. Keep full test inventories in the saved record.
Use **Done**, **Try it**, and **Next** for the chat reply after publishing.

Before publishing,
read top to bottom and split any bullet that covers several different steps.

Before publishing, save the exact PR body to a file and have the Engineering
Lead run `python3 -B scripts/check-pr-format.py <body-file> --title "<exact title>"`. In a consumer
checkout without a repo-local checker, use the same script from the installed
Ody checkout. Fix format errors and check the same file again, then use it as
the PR body. Review technical claims against the diff and recorded evidence.

Use an outcome title such as **Preview changes to a business profile**.
Put story and checkpoint identifiers in the handoff, where they help review.
Keep the PR body to 175 words. Give one to three short solution steps and
put the reviewer actions first under How to verify it. This also applies
when the build command publishes the PR.

$ARGUMENTS
