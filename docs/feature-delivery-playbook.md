# Feature delivery playbook

A short, reusable path from an owner request to accepted code. It exists to
reduce cycle time without weakening the owner decisions that Ody records.

Use it as the shared reference for the agent team. Project-specific commands,
architecture and conventions still belong in the consumer's `AGENTS.md`.

## Native delivery

Schema 22 adds a direct story revision and approval ledger. A draft story and
its ordered checkpoint outline are saved as native story revisions. The owner
reviews and approves one exact revision with the interactive CLI; approval
records the story, its planned checkpoint behaviors, reviewed new requirements
and links to existing requirements and decisions in the graph.

Approving a story also establishes the execution authority and contracts for
its checkpoints. Each checkpoint is still planned, approved, built and accepted
separately. Proposal tables and proposal CLI commands remain only for upgrading
older databases and reading historical approvals; the active workflow does not
create or approve proposals.

## Choose the path first

| Work | Path | Stop when |
| --- | --- | --- |
| Question, explanation, investigation | Read-only. Use the engineering handoff and the relevant records. | The question is answered. No story. |
| Small, low-risk defect or copy change | One story, one checkpoint. | The owner accepts the candidate. |
| New observable behavior | One story, one to three checkpoints. | The owner accepts the last candidate. |
| Architectural or cross-cutting change | Story, architecture comparison, staged checkpoints. | The owner accepts, or explicitly stops. |

Do not use the full path for a question. Do not skip the owner decisions for
code that changes agreed behavior.

## Command sequence

The README section `## From requirement to merged story` is the full walkthrough. In short:

1. Write the requirement under `delivery/<milestone>/REQUIREMENTS.md` (or paste it).
2. `/ody/start` drafts native stories with checkpoint outlines.
3. `/ody/story` or `/ody/discuss` refines the draft; discussion stays read-only.
4. `/ody/approve <story>` shows the owner's `approve-story` command. Story approval comes first.
5. `/ody/checkpoint` plans the next checkpoint after story approval.
6. `/ody/approve <checkpoint>` shows the owner's `approve-checkpoint` command.
7. `/ody/build` builds in the approved scope; `--dry-run` stops before edits.
8. `/ody/verify` and `/ody/review` check the evidence and findings.
9. `/ody/accept` shows the owner's `accept-implementation` command.
10. Repeat steps 5-9 for each remaining checkpoint; the final one verifies the end-to-end check.
11. `/ody/pr` prepares the story PR after end-to-end verification.
12. `/ody/ci` explains the actual CI result.
13. `/ody/merge` checks merge readiness; the owner decides.
14. `/ody/resume` recovers the next action in a fresh chat.

Story approval precedes checkpoint planning. `/ody/approve` and `/ody/accept` only show the owner CLI command; they do not record the decision. `authorize-implementation` is only for a material revision of an approved checkpoint scope.

## 1. Intake

Capture only what changes the next decision:

- The outcome the owner wants.
- The observable difference for the user.
- What is explicitly out of scope.
- One concrete example, including a failure case.
- Constraints that are fixed for this assignment.
- The owner decision still missing, if any.

If the owner has already decided, do not re-open the decision. Quote the
owner's wording verbatim in the handoff to specialists.

## 2. Story draft

A story states who gets what and why. It also carries:

- Observable expected behavior.
- The implementation approach at a useful level.
- One end-to-end check.
- Ordered checkpoint outlines, each with an outcome and a check.
- The paths the work may touch.
- The source of the requirement.

Explain why the story is one useful outcome and why its checkpoints are
separate. Save it as a native story draft and confirm the digest the owner will
approve. A draft is not agreed engineering knowledge.

## 3. Checkpoint plan

The checkpoint is the unit of implementation and review. Keep it to one
observable behavior.

Include:

- The one-sentence outcome.
- The behavior and criteria this slice proves.
- The files and functions expected to change, inside the authorized scope.
- The checks to run and the expected result.
- What is explicitly not built in this slice.
- The one decision the owner still needs, if any.
- The main risk and its mitigation.

Do not start a second checkpoint on the same contract revision while one is
open. Do not widen scope to avoid a contract revision. A material plan change
returns to the owner for renewed approval.

## 4. Build and evidence

Build only inside the approved checkpoint scope and baseline commit. Record the
actual changed paths, observed test results and the exact Git candidate. A tool
permission is not approval; a recorded candidate is not accepted work.

## 5. Verification report

Report against the exact candidate commit and record revision.

| Criterion | Check | Observed | Establishes | Does not establish |
| --- | --- | --- | --- | --- |
| Criterion 1 | Command or manual step | Pass/fail and output | The behavior exercised | Other paths, environments or guarantees |

Then list:

- Uncovered criteria.
- Failed or blocked checks.
- Checks not run.
- Assumptions and remaining risk.

A passing check supports only the case it exercised. Do not call a behavior
verified when any scoped criterion has no passing observation at that exact
revision and commit.

## 6. Review and acceptance

The independent reviewer judges the candidate against criteria and scope. The
quality engineer judges the evidence. The owner accepts.

A finding blocks when it shows an unmet criterion, a scope violation, an
unproven critical guarantee, or a later acceptance would be unsafe. State the
remedy. Do not inflate severity.

Acceptance remains the owner's decision. A clean review is not acceptance.

## 7. Story PR and merge

Use one PR per story by default, preserving its checkpoint commits. Use the
repository pull-request template and applicable labels. Explain the
user-visible result, how it works, the tests and evidence, and anything still
open. Before the owner authorizes the merge, check the base branch, reviewed
head, accepted checkpoint commits and CI.

## Resume and reporting

A fresh chat starts from the engineering handoff and the latest native story.
The board, terminal graph, reports and handoff must agree on what is accepted,
what is blocked and what comes next. Keep archived milestones outside intake.

## Speed rules

- Start from the engineering handoff; do not re-discover approved context.
- Answer simple questions directly. Do not create a story for every idea.
- Reuse the stored story and checkpoint records instead of restating them.
- One behavior per checkpoint; one checkpoint in flight per contract revision.
- Put the smallest useful test first; widen only when the claim requires it.
- Stop after two failed attempts and return the observed failure and the
  decision needed.
- Do not repeat a full audit for a small change. Match verification to risk.
- When a contract becomes stale, stop and report the changed scope. Do not
  silently rebase or retry against newer knowledge.

## Quality rules

- Approved knowledge is not implementation authorization.
- A saved story is not an approved story.
- A proposed checkpoint is not permission to work.
- A registered candidate is not accepted work.
- `VERIFIED` needs every scoped criterion covered at the exact revision and
  commit.
- Evidence is recorded, not executed. Name what was observed and what was
  asserted.
- Scope checks detect; they do not prevent. Report an out-of-scope edit rather
  than hiding it.
