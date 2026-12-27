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

| Lane | Work | Path | Stop when |
| --- | --- | --- | --- |
| **Quick** | Bugfix, copy change, small refactor | Inspect code → 5-line diff plan + check command in chat → owner "go" → `builder` + `verify_checkpoint`. No story file. | Checks pass and owner sees the diff. |
| **Standard** *(default — 2 touchpoints)* | New observable behavior and features | `/ody/plan` once (1 story + minimal checkpoints + `FEATURE-MAP.json`) → `/ody/build` runs `builder`, `verify_checkpoint` (auto-syncing `Built`/`How` to the SQLite Knowledge Graph), silent fresh-context `reviewer`, and PR creation in one shot. | Owner merges the PR or moves to the next checkpoint. |
| **Strict** *(opt-in)* | Auth, billing, migrations, breaking API, core architecture | Native story + checkpoint plans → owner CLI approvals → `builder` + `verify_checkpoint` → mandatory `reviewer` (`record_checkpoint_review`). | Owner accepts each immutable candidate. |

Do not use the full path for a question or tiny fix. Do not skip owner decisions for code that changes agreed behavior.

## Command sequence

In short (see `WORKING-WITH-ODY.md` for the overview):

1. `/ody/resume` — short live snapshot of what is **Built**, **Stopped at**, and **Next**.
2. `/ody/plan <feature>` — updates `FEATURE-MAP.json` and 1 lean story with minimal checkpoints.
3. `/ody/build <target>` — runs build → `verify_checkpoint` (`.ody.toml`, auto-syncing the SQLite Knowledge Graph) → silent `reviewer` check → PR in one shot (no separate approve/review/accept pauses in Standard lane).
4. Optional owner tools: `ody-mcp sync --state <db>`, `ody-mcp review --batch`, `ody-mcp board --enable-actions`.
5. Opt-in `Strict` native gates: `approve-story`, `approve-checkpoint`, `accept-implementation`.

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
