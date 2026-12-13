---
description: "<checkpoint or approved group> — Build within the saved checkpoint approvals"
agent: product-orchestrator
---

Use story-delivery. Resolve the checkpoint, verify its exact recorded approval
and baseline, and delegate within scope. Record progress, observed tests and the
exact Git candidate. With --dry-run, report the plan and stop before edits.
The checkpoint must already be approved.

If the plan says **Run by** — Owner, or the owner asks to perform the setup
themselves, use the owner-run walkthrough in story-delivery. Explain the
purpose, expected result, and the first action they run. Leave the actions
assigned to them for them to perform. Ask for the relevant evidence when
they return, then review it under the checkpoint's normal workflow.

When the owner requests a story build, resolve the group from its reviewed
story plan. Check each checkpoint's exact approval and base. Run independent
work in parallel in separate worktrees. Build dependent work in sequence
as soon as its prerequisite commit is available and the saved workflow
permits it. A completed build does not require a separate owner review
before you continue ready work. Stop affected work for an actual blocker,
missing required approval, a material plan change, or an owner-run step.
Continue the other ready work. With --dry-run, show this order and readiness
without editing.

Keep one branch, test record, and reviewed result per code checkpoint.
Reuse verified builds and existing PRs where the commit and scope match.
When asked to open the PRs, publish one reviewable PR per checkpoint using
the existing PR workflow. Stack dependent PRs on the prerequisite branch
when it is still open. Hand back the set together with the scope, test or CI
status, review order, and any blocker. Approval to build and a request to
open PRs do not authorize a merge or owner acceptance.

Send feedback about an open PR to the same branch. Review the updated
commit and rerun affected checks, including the checks of any dependent
PR whose base changed. After the checkpoint PRs merge, run the story's
end-to-end walkthrough. If it uncovers a gap that needs code changes, plan
a small follow-up checkpoint for approval and give it its own PR. The owner
accepts the story after reviewing the combined result and its evidence.

$ARGUMENTS
