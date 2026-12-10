---
name: story-delivery
description: Refine owner requirements into reviewable delivery stories and execute approved checkpoints with board-visible evidence.
---

# Story delivery

When the owner asks to plan delivery from a requirement, use this workflow.
Use the current requirement, active records, code and tests. Respect consumer
instructions about excluded or archived material. Use the consumer's story
and checkpoint templates when installed, or the copies in this skill's
templates directory.

## Explain one user action from screen to saved result

Use one real scenario from the requirement or a named test fixture.
Start with what a person sees and does. For technical-only work, start
with a concrete input and say which later user action depends on it.
Use short steps and bold labels. Carry the same example through the plan,
implementation updates, review, and acceptance.

1. **On screen** — Name the page, section, control, and action. Say what
   the person sees before and after.
2. **In the backend** — Say what the page sends or asks for, which rule
   applies, and what comes back. Introduce the actual file and function
   at the step where they make a difference. Mark proposed names as such.
3. **Read or saved** — Say which business's data is read, what is written,
   and what should still be there after refresh. For a read-only action,
   say that it reads existing data. If an action is refused, explain why
   and what the person sees.
4. **Check it** — Give the exact action or test and expected result.
   Separate what was observed from what remains planned.

Use the words the person sees on screen. Define a necessary technical
term the first time it appears. For example, a draft is saved business
information the owner can still edit. Start short chat updates with the
behavior that now works or the problem the person will notice. Keep
paths, commands and counts beside the explanation they support.

## Explain how a developer builds the feature

In a story, summarize the engineering layers each checkpoint advances.
In the checkpoint plan, walk through the layers that matter: database
and migrations, backend models and API, frontend pages and components,
then the check that proves they work together. For each layer, state
what already exists, what changes, why it belongs there, and what it
hands to the next layer. Link files and functions in that explanation.
Mention unchanged layers when reuse is important to the design.

Under scope, name the next checkpoint that delivers each important
deferred action, or say it is unplanned. Explain what the person can
try when that work lands. Use the same structure for PR walkthroughs.

## Review the writing before presenting a draft

The Engineering Lead drafts the plan. The Product Orchestrator checks these
four points before presenting it. Return a weak draft to the Engineering
Lead for revision before asking the owner to approve it.

1. **Title** — Give the story one customer outcome and each checkpoint one
   concrete result. For new plans, use the checkpoint's exact title in its story.
2. **Example** — Carry one concrete case through intent, behavior, design,
   verification and the handoff to the next checkpoint.
3. **Design** — Follow the example from input to result. Group by
   responsibility. Explain what each part achieves and why before naming
   the files and functions that do it.
4. **Proof** — Tie each important behavior to a check and its expected
   result. Say what the owner can try in the app and what needs a technical
   check.

## Save the feature map during intake

Draft the user's journey in order before asking for agreement on the story
split. For each step explain the action, the expected result and how the
owner could verify it. After saving the story drafts, have the Engineering
Lead save the map alongside the requirement in
`delivery/<milestone>/FEATURE-MAP.json`. Keep the story and checkpoint scope
with their own records.

The JSON has a `title`, an `outcome` and an ordered `steps` array. Each step
has a stable slug `id`, `action`, `expected`, `proof` and a `work` array.
Use `engineering` with relevant `database`, `backend` and `frontend` notes
to show what is built or reused for the step. Use `later` to name the
next planned capability and its checkpoint or story. Say when unplanned.

- Native work uses `{"kind":"native","story":"<story UUID>"}`. Add
  `"checkpoint":"<exact saved step title>"` to link one checkpoint.
- Markdown work uses `{"kind":"markdown","story":"delivery/<milestone>/<story>/STORY.md"}`.
  Add `"checkpoint":1` to link checkpoint 01.
- Keep `work` empty when no story or checkpoint covers a step. Ody reads
  status from the linked record. Revise the map when the plan changes.

Use `get_markdown_delivery` to verify the saved links. Show the map and
uncovered steps before asking the owner to approve the story breakdown.
On resume, use the same map to explain why the next checkpoint matters.

## Plan dependencies before parallel builds

For each checkpoint, record **Builds on** in the story and the checkpoint
plan. Use **Independent** when it can build and be checked against the
current baseline. Otherwise, name the earlier checkpoint and what it
supplies. Record owner holds separately. Discuss and plan dependent work
in parallel. Before building, check the required work is available in
the selected base and call out shared files, API contracts or migrations.
Each build and acceptance needs its own plan and evidence.

## Discuss and save

The Product Orchestrator coordinates the discussion and gives one coherent
recommendation. Ask the Product Analyst to challenge customer behavior and
exceptions, the Software Architect to check material design choices against
the code, and the Independent Reviewer to identify assumptions that could
change scope. Bring in the relevant specialist for a specific question.

When asked to save a story, the Engineering Lead calls
`ody_save_delivery_story` (native) with the current graph revision and the story plan:

- **User outcome** — actor, need, benefit, and the current source of intent.
- **Expected behavior** — short, observable rules. Record unsettled decisions
  during discussion. Resolve blocking questions before saving a plan for approval.
- **Approach** — one short component-level design and repository-relative
  allowed paths, based on the actual code.
- **End-to-end check** — concrete action and expected result.
- **Checkpoints in order** — one title, outcome and check per checkpoint.
  Detail files and functions when preparing the next checkpoint.

Save each story the owner asked to track. The board’s **Stories** tab shows
draft outcomes, checks, and checkpoint order. To revise a draft, call the
same tool with its story ID and expected revision. Include the full updated plan and relevant requirement and decision links. After the owner approves a story, rely on its saved
scope. Discuss material scope changes before further work and record them
as a follow-up story. Planning commands that the owner explicitly requests
as read-only stay read-only.

## Approve, build and review one checkpoint

1. Give the owner the interactive command
   `ody-mcp approve-story --state <db> --story <id> --revision <n>`.
   Use the project’s configured state and launcher. The owner runs it.
2. Read `ody_get_delivery_story`. Use the first **Ready to plan** checkpoint,
   its exact contract and revision, title, outcome and criterion IDs.
   Explain the expected behavior and solution design, group files by responsibility, and show what each check proves. Then
   call `ody_start_implementation_checkpoint`. Include each checkpoint
   criterion. The final checkpoint also includes the end-to-end check.
3. Link the saved plan on the board. Give the owner the interactive
   `ody-mcp approve-checkpoint` command. Wait for the checkpoint to be
   **Approved to build** before delegating source edits.
4. Record a progress event when building starts. Work within the approved
   files and functions. Record a blocker if the plan needs an owner decision.
   Run checks, register the exact Git candidate, record evidence against its
   criteria, and attach it to the checkpoint. Ask the Quality Engineer or
   Independent Reviewer to review the same candidate where appropriate.
5. Share the board’s progress and test evidence link. The owner runs
   `ody-mcp accept-implementation --state <db> --candidate <id> --checkpoint <id>`.
   The story shows the next checkpoint once the current result is accepted.
   Closing the story requires recorded verification of its end-to-end check.

Keep the owner decision in the native story and checkpoint workflow. Agents draft
and verify work within its authorized scope. The owner approves the story and
checkpoint, then accepts the reviewed candidate. Use the same plan and evidence
when updating the delivery progress, graph and board.

## Present a checkpoint result for acceptance

Use four short sections in this order:

1. **What you can try now** — Explain the result using the plan's business
   example. Give a concrete action and what the owner should see. For a
   backend-only checkpoint, say where the behavior can be verified.
2. **What the evidence proves** — Group observed checks by behavior or
   boundary. Put counts, commands and candidate identifiers in evidence links
   or a short detail line when needed to identify the exact result.
3. **What needs your attention** — Give the acceptance verdict first.
   Separate blocking issues from follow-ups and story-level work. Keep a
   failing command visible, explain what it means, and report only the cause
   supported by evidence. Distinguish a warning from a failed check.
4. **Next action** — Give one action for the named record. When blocked, give
   the step that clears the blocker. For a ready native checkpoint, give the
   exact interactive owner command using its recorded candidate and checkpoint
   IDs. For a Markdown checkpoint in a project with a Markdown delivery
   workflow, point to that project's explicit owner acceptance command.

Resolve the authority of the named record before choosing the action. A
Markdown working-tree result has different evidence from an immutable native
candidate. Verify its identity against the saved result before presenting it
as ready, and never infer native acceptance from a Markdown decision.

## Explain a change in a pull request

Keep relevant design decisions, failure cases, observed checks, and open
issues when making a description easier to scan. Use short bullets under
the step they explain. When a Markdown checkpoint has a GitHub PR, save
its URL as `**Pull request** — <url>` so the board can show its status.


Use the consumer repository's PR template. Lead with **Problem and outcome**.
Under **Problem today**, name the existing action and the specific result it
cannot deliver. Include the extra step it requires if that is the problem.
State it as current behavior in one or two sentences. Use a plain description
of the missing capability in **Feature**. Under **After this PR**, give a concrete
starting state, action, and result a reviewer can look for. For a backend-only
or tooling change, use a real test input or developer command.

Read the diff and relevant tests before writing. Trace that same example from
entry point to result. Use short action headings and bold lead-ins for what
starts the step, which rule the code applies, and what it passes on. Introduce
the important files and functions inside the explanation of that rule. Group
wiring and generated files with the behavior they support.

Use the exact visible labels or error messages when they matter. Say what
appears, changes, is saved, or is refused. For example, replace “shows coverage
and gaps” with the section to open, the missing fact to look for, and the
label the code actually renders. If the code exposes raw keys, show one as
written. Keep a planned walkthrough distinct from a check that actually ran.

For each important behavior, give the exact check and observed result, or
report what still needs verification. Finish with the owning or prerequisite
PR, the next part of the solution, and the actual review status.
