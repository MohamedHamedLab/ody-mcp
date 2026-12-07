# Ody MCP

**Shared engineering knowledge for teams that build with AI.** Ody records
what the team agreed to build, what the owner authorized, and which behaviors
were verified on a particular Git commit.

The [Model Context Protocol](https://modelcontextprotocol.io) gives compatible
clients access to the same Ody project. Git holds the code and its history.
Conversation history belongs to each client, so a new session can recover the
decisions it needs from Ody and resume from an exact commit. The full agent
workflow has been verified in OpenCode. Cross-client and team workflows are
planned in the V2 roadmap.

[Get started](#get-started) · [Workflow](#how-a-feature-goes-from-idea-to-verified-code) · [Scenarios](#example-scenarios) · [CLI reference](#cli-reference) · [MCP tools](#mcp-server-and-tools) · [V2 roadmap](ODY-V2-ROADMAP.md)

![Captured terminal output showing Ody project status and two passing correction tests.](docs/images/ody-cli.png)

*Actual CLI output and test results from a disposable ODyseAI correction demo.
The [story graph below](#story-graph-and-completion) shows what evidence the tests
provided and what still needs checking.*

## Get started

Ody requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/). From the
`ody-mcp` repository, install the dependencies:

```bash
uv sync
```

Initialize a database for a project. Replace the project path with the actual
repository path and choose a state path outside the worktree:

```bash
ody_project="/absolute/path/to/odyseai"
ody_state="$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"

uv run ody-mcp init \
  --project "$ody_project" \
  --state "$ody_state" \
  --name "ODyseAI"

uv run ody-mcp status --state "$ody_state"
```

For an existing project, use the state path already registered for it. The
status command shows its schema version and engineering graph revision.

### Database and schema

`init` creates a new database at **schema v20** with an empty engineering graph.
Ody supports databases at schema v5 or later. Implementation evidence requires
v6 or later, and implementation contracts require v7. Recording an
implementation contract's execution scope requires v11; reading existing
contracts remains available from v7. Contract revision history requires v12,
owner authorisation of a contract revision requires v14, and owner revocation
or automatic supersession of a contract revision requires v14. Request ids
require v8:
on a v5-v7 database, `draft_change` and `revise_proposal` still work without a
`request_id`. Record revision graph attribution requires v9: on a v5-v8
database, `get_record` still returns the latest or exact revision, but an
as-of graph revision query needs the v9 column. Proposal withdrawal requires
v10: on a v5-v9 database, approval, revision and query still work, but
withdrawal reports `SCHEMA_UPGRADE_REQUIRED` until the database is migrated.
The v7 to v8 upgrade adds the `request_receipts` table used for replay. The v8
to v9 upgrade adds a nullable graph revision to every record revision and an
index for as-of lookup. The v9 to v10 upgrade adds nullable withdrawal
attribution columns to proposals. The v10 to v11 upgrade adds nullable
`baseline_commit` and `allowed_paths` columns to implementation contracts for
queryability; the stored contract payload remains the source of truth. The
v11 to v12 upgrade gives contracts a revision history: every existing contract
is backfilled as authorized revision 1 with a digest over its stored payload,
and contracts gain a `current_revision` marker. The v12 to v13 upgrade adds
nullable `authorized_by`, `authorized_at` and `authorized_graph_revision`
columns to contract revisions and backfills revision 1 from the attribution
already recorded in its payload. The payload and digest are not rewritten. The
v13 to v14 upgrade widens the revision state constraint from draft/authorized
to draft/authorized/revoked/superseded and adds nullable `revoked_by`,
`revoked_at`, `revocation_reason` and `superseded_by_revision` columns. SQLite
cannot widen a CHECK constraint in place, so the table is rebuilt with every
row, payload and digest preserved; the new columns stay NULL because nothing
was revoked or superseded before this schema existed. The v14 to v15 upgrade
adds nullable `repository_root`, `baseline_commit`, `baseline_dirty`,
`baseline_dirty_paths` and `baseline_captured_at` columns to contract
revisions. `baseline_commit` is backfilled only from a payload that recorded
one; repository identity, dirty state and capture time stay NULL because no
authorization captured them before this schema existed. The v15 to v16 upgrade
adds the `implementation_candidates` table, which records one immutable commit
under one exact contract revision together with the scope verdict computed at
registration. Nothing is backfilled, because no candidate existed before this
schema existed. The v16 to v17 upgrade adds the `implementation_checkpoints`
and `implementation_checkpoint_events` tables. A checkpoint records one
coherent unit of authorised work under an exact contract revision, with
append-only events and at most one non-terminal checkpoint per revision.
Nothing is backfilled, because no checkpoint existed before this schema
existed. Completion is not acceptance. The v17 to v18 upgrade rebuilds
`implementation_checkpoints` to widen the status CHECK with `proposed` and add
`plan`, `approved_by` and `approved_at` columns. SQLite cannot widen a CHECK in
place, so the table is rebuilt with every old column, status and both foreign
keys preserved. A pre-existing checkpoint gets one honest placeholder plan that
says no structured plan was captured, because none existed before schema 18;
`approved_by` and `approved_at` stay NULL and the status is unchanged. The
graph revision, proposals and events are untouched. The v18 to v19 upgrade adds
the `implementation_reviews` and `implementation_findings` tables. A review binds
to one exact candidate; findings are append-only and move through a small
lifecycle. Nothing is backfilled, because no review or finding existed before
this schema existed, and the graph revision is untouched. The v19 to v20 upgrade
adds the `implementation_acceptances` table. An acceptance records the owner's
judgement about one exact candidate, pins the facts it was given and binds to a
digest. Nothing is backfilled, because no acceptance existed before this schema
existed, and the graph revision is untouched.
Run an explicit migration when upgrading an existing database:

```bash
uv run ody-mcp migrate --state "$ody_state"
```

A migration advances only `schema_version` and its documented tables; it does
not change `graph_revision` or proposal digests. The v8 to v9 upgrade leaves
every existing record revision attribution as NULL. It never guesses or
interpolates a historical graph revision.

Revisions written from schema 9 record the graph revision that produced them,
so `get_record(at_graph_revision=...)` can return what a record said at or
before that graph revision. Revisions written earlier are marked unknown, not
reconstructable, and are not returned by as-of queries. Ody does not claim
complete historical replay.

Keep experiments in a separate initialized database. Use owner approval to
bring agreed product knowledge into the real project.

### Connect OpenCode

Install the reusable agents, skills, and shared permission configuration in the
consumer project's `.opencode/` directory. Merge the following server registration
into that project's OpenCode V2 configuration. Use the actual Ody installation,
repository, and database paths. [OpenCode setup and role permissions](.opencode/README.md)

```json
{
  "mcp": {
    "servers": {
      "ody": {
        "type": "local",
        "codemode": false,
        "command": [
          "uv", "run", "--directory", "/absolute/path/to/ody-mcp",
          "ody-mcp", "serve",
          "--project", "/absolute/path/to/odyseai",
          "--state", "/absolute/path/to/engineering.sqlite3"
        ]
      }
    }
  }
}
```

Open a fresh OpenCode session in the consumer project and start with
`product-orchestrator`. A first prompt could be:

> Show me what Ody has recorded for this project. Then help me clarify a feature
> idea. Keep the discussion read-only until I ask for a proposal.

### Connect another MCP client

Use the same `ody-mcp serve` command and absolute paths in the client's local
stdio MCP configuration. The server checks that the supplied project directory
matches the one registered in the database. Review the client's tool permissions
before enabling write operations. For interactive tool inspection:

```bash
npx @modelcontextprotocol/inspector uv run ody-mcp serve \
  --project /absolute/path/to/odyseai \
  --state "$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
```

## What Ody helps teams solve

A developer picks up a feature in a fresh chat. The code and tests are in Git,
but the owner’s decision, the approved scope, and the reason for the latest
change may be spread across previous conversations. Ody gives that developer
and their agent a project record they can retrieve before making changes.

- **Recover the decision.** Look up the linked story, requirement, behavior,
  and architecture decision. Their revision history lets you see what changed
  and, where available, which approved proposal established it.
- **Check the scope before editing.** Explore ideas in conversation, turn an
  agreed change into a proposal, and ask the owner for a separate implementation
  contract. If a scoped requirement or behavior changes, Ody can flag the contract
  as stale.
- **Show what was verified.** Tie observed checks to the behavior revision and
  Git commit. A reviewer can see the test evidence and identify what still
  needs checking before accepting the work.

## Record types

Ody stores four kinds of engineering knowledge: requirements, user stories,
behaviors and decisions. Each record has a stable id and a revision that
increases whenever the record is revised. Relationship kinds, their direction,
and what impact analysis does with them are described in
[relationship semantics](docs/relationship-semantics.md).

Acceptance criteria belong to a behavior and have their own stable id and
statement. Criterion identity is the **id within the behavior's lineage**, not
the statement text:

- Two criteria are the same criterion iff they share an id in the same
  behavior lineage.
- The same id with the same statement is unchanged and may keep prior passing
  evidence.
- The same id with a changed statement is a **meaning change**. Prior evidence
  for that criterion does not apply to the new meaning. Evidence is bound to
  an exact behavior revision, and every revision increases the record
  revision, so the new meaning cannot inherit the old result.
- A new id is a new criterion and never inherits evidence.
- A removed id is a removed criterion. Historical evidence remains readable
  against the revision it was recorded for.
- Duplicate criterion ids within one behavior revision are rejected.

Stable ids are a human responsibility preserved by the drafting tools. When
you revise a behavior, reuse an id only when the criterion still means the same
thing; give a new id to a genuinely new criterion.

## How a feature goes from idea to verified code

Consider a business owner who wants ODyseAI to suggest corrections to business
hours. The owner should have the final say over what gets saved.

```mermaid
flowchart LR
    A["Agree on behavior"] --> B["Approve proposal"]
    B --> C["Authorize one scope"]
    C --> D["Test, implement, review"]
    D --> E["Verify the commit"]
```

### 1. Turn the idea into behavior you can test

Start with the Product Orchestrator and describe the rule in plain language.

> ODyseAI can suggest a new closing time. The business owner's confirmation
> is required before saving it. Explore the cases we need to agree on before
> preparing a proposal.

The Product Analyst can clarify the cases. The Independent Reviewer can challenge
assumptions, such as whether suggesting a new time should itself change the
saved value. Given a saved closing time of **5 pm** and a suggestion of **6 pm**,
the owner can agree on these outcomes:

| When | Then |
| --- | --- |
| A correction is suggested | The saved time stays at 5 pm. |
| The owner confirms it | The saved time becomes 6 pm. |
| The owner declines it | The saved time stays at 5 pm. |

### 2. Review the proposal and authorize the first checkpoint

The Engineering Lead records the agreed rules and examples in a draft. It
validates the revision and can compare it with a previous draft if you make
changes during review. You [approve the exact proposal revision](#human-approval)
that reflects your decision. Then you [authorize the implementation scope](#implementation-authorization)
for the first checkpoint, such as suggestion and confirmation.

The handoff to the Implementation Engineer includes the contract ID, the
behavior to implement, the likely code paths, and the checks planned for that
checkpoint.

### 3. Build and review one change at a time

For new behavior and fixes, the Implementation Engineer starts with a test
that fails for the expected reason. It makes the smallest change that passes
the test and reruns the related checks. The Quality Engineer independently
checks the diff against the approved acceptance criteria and identifies any
gaps.

Review the diff and observed test results before accepting the checkpoint.
Record verification against the accepted Git commit, including the behavior
revision, checked criteria, method, outcome, and evidence reference. The
[next reviewer](#example-scenarios) can retrieve that result even in a fresh
session. [Prompts for each checkpoint](WORKING-WITH-ODY.md)

## Story graph and completion

![Rendered Ody story graph for the correction demo, showing passing confirmation checks and missing evidence for declining a correction.](docs/images/ody-story-graph.png)

The disposable demo ran two passing tests, one for suggesting a correction
and one for confirming it. The graph shows passing evidence for those checks
and a gap for declining the correction. On the captured run, the story was not
fully verified on the selected commit.

Find the story with `list_records(kind="story")` or `search_records` and call
`get_story_graph(story_id, source_commit)`. The result includes the linked
records, acceptance criteria, evidence statuses, and Mermaid source. To export
the same diagram from a terminal, set `ody_story_id` and `ody_source_commit` to
the story ID and full Git commit hash.

```bash
uv run ody-mcp story-graph --state "$ody_state" --story "$ody_story_id" \
  --source-commit "$ody_source_commit" > story.mmd
```

Verification status is derived from evidence, never recorded. The six values
are `not_verified`, `partially_verified`, `failed`, `verified`, `blocked` and
`stale`. Precedence is any failure, then any block, then full verification,
then partial verification, then stale evidence, otherwise not verified.
`verified` requires a passing observation for every acceptance criterion of
every behavior in scope at the exact record revision and Git commit. A passing
observation without acceptance-criterion IDs cannot verify a behavior, and
uncovered criteria are listed. Evidence for another revision or commit is
`stale`. Observations with the same method are grouped and all evaluated, so a
later pass cannot hide an earlier failure or block. Requirements have no
acceptance criteria, so one applicable passing observation verifies a
requirement. The [implementation contract report](#implementation-contracts-2-tools)
uses the same vocabulary and coverage arithmetic; it differs only in scope.

## Example scenarios

### A developer picks up an existing requirement

> Find the approved behavior for declining a correction. Show me the
> current contract, the files where the rule belongs, and the first test
> you would write. Wait for me to authorize the checkpoint.

The engineer retrieves the exact records and scopes the next code change.
A missing authorization or superseded requirement goes back to the owner
before edits begin.

### A customer reports a regression

> The saved time changed before I confirmed the suggestion. Reproduce it
> on the affected commit and show me which approved rule it violates.

The reviewer checks the existing behavior, reproduces the failure, and
links it to a criterion. The engineer can then propose a focused fix and
rerun the regression test after authorization.

### A policy change may affect other work

> We are considering allowing a manager to confirm corrections. Which
> stories, decisions, and tests depend on the current owner-only rule?

The Lead follows the relationship graph, identifies affected work, and
presents the decision to the owner. An approved revision updates the agreed
rule and gives the team a new basis for scope and verification.

### A teammate or another agent takes over

> Resume from this story, contract, and full Git commit. Tell me what
> passed, what still needs evidence, and which decision is waiting for me.

The receiver retrieves the approved scope from Ody and compares the handoff
with the actual checkout. The team can pick up from the last accepted checkpoint
using Git and Ody as references. [Cross-client handoff roadmap](ODY-V2-ROADMAP.md)

### A reviewer needs to decide if a checkpoint is ready

> Show the acceptance criteria for this contract on the commit I’m
> reviewing. For each one, show the check, result, and evidence.

The Quality Engineer opens the report for that commit and explains failed
checks and uncovered criteria. The owner can accept the checkpoint or ask
for another focused change. [Verification guidance](.opencode/skills/verification/SKILL.md)

## CLI reference

| Command | Use it to |
| --- | --- |
| `init` | Initialize a database for one project. |
| `status` | Inspect project identity, schema version, and graph revision. |
| `handoff` | Print the read-only engineering handoff bundle as JSON. |
| `brief` | Render one checkpoint plan as a locked Markdown brief with a plan digest. |
| `proposal-brief` | Render one proposal revision as a digest-bound Markdown brief to read before `approve`. |
| `contract-brief` | Render one contract revision as a digest-bound Markdown brief to read before `authorize-implementation`. |
| `report` | Render one checkpoint report of what was built and observed. |
| `status-report` | Render the engineering handoff as a generated project status document. |
| `traceability-report` | Render the traceability report as a generated Markdown document. |
| `migrate` | Upgrade an existing database explicitly. |
| `serve` | Launch a local stdio MCP server from a configured client; `--profile` selects `reader`, `drafter`, `implementer`, `reviewer` or `full` (default). |
| `story-graph` | Export a story graph for a Git commit as Mermaid. |
| `approve` | Preview and apply an exact proposal revision in the owner’s terminal. |
| `approve-checkpoint` | Preview a proposed checkpoint and its plan, then approve it to start work. |
| `authorize-implementation` | Authorize an exact implementation scope or one contract revision as the owner. |
| `revoke-implementation` | Revoke one authorized contract revision with a recorded reason. |
| `accept-implementation` | Preview one candidate and record the owner's acceptance after interactive confirmation. |
| `acceptance-brief` | Render one candidate's acceptance preview as a digest-bound Markdown document. |

Run `uv run ody-mcp --help` for the command list or use `--help` on a subcommand.

## Proposals and validation

A proposal records intended changes and open questions against a base graph
revision. The base graph revision is recorded and shown for context, but it is
not a freshness gate: unrelated work elsewhere in the graph does not invalidate
a proposal. A revision is stale only when a record it creates already exists, a
record it revises has moved, a relationship it argues about changed, a decision
that actively constrains one of its touched records changed since drafting, or a
relationship incident to a touched record was retired elsewhere. Each revision
has a digest and remains in history. Optional `provenance` carries the original
owner intent, explicit owner decisions, and source references. The Lead can
submit operations inline or use a JSON document under `.ody/proposals/`.
[Proposal authoring skill](.opencode/skills/engineering-proposals/SKILL.md)

Validation simulates the proposed operations in a rollback transaction. Use its
result to see whether the revision is current, whether its touched records,
relationships and constraining decisions are still in the expected state,
whether changes apply cleanly, and whether blocking questions need a decision.
The owner decides whether the proposal describes the behavior the team should
build.

`draft_change` and `revise_proposal` accept an optional `request_id`. Reusing
it with an identical payload replays the original proposal or revision instead
of writing a second one. Reusing it with different content, or across the two
operations, raises a conflict. Receipts are stored in schema v8 and replay
survives reopening the database; on schema v5-v7 the same tools work without
request ids.

## Human approval

Set `ody_proposal_id` and `ody_revision` to the exact values returned by the
Lead. The owner runs the command in an interactive terminal and confirms
after reading its preview. Without an interactive stdin and stdout, the
command refuses with `AUTHORIZATION_REQUIRED`.

```bash
uv run ody-mcp approve \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision"
```

Ody builds the preview from a read-only snapshot that is rolled back before
the prompt. The preview shows the project name, id and repository root; the
proposal id, title, revision, status and eligibility; the exact SHA-256 digest;
the base and current graph revision; the summary, rationale and provenance
(owner intent, owner decisions and source references); record creations;
revised records with their current and proposed content, field changes and
added, removed or changed acceptance criteria; relationship additions and
retirements with source and target titles and any problems; blocking and
non-blocking open questions; validation issues; and any existing approval.

On confirmation, Ody re-reads and re-verifies everything in one
`BEGIN IMMEDIATE` transaction using the previewed digest and project identity.
Approval therefore applies only to the exact revision that was shown. Repeating
approval for the same applied revision and digest is idempotent and returns the
existing approval. Repeating it for a different revision or digest fails with
`APPROVAL_MISMATCH` or a digest mismatch and changes nothing. Approval applies
once per proposal. [Approval implementation](src/ody_mcp/application/proposal_approval.py)

## Implementation authorization

After a proposal is applied, the owner selects which approved requirement
and behavior revisions may be implemented. Set `ody_record_id` to an eligible
record ID. Repeat `--record` for a subset of the proposal, or omit it to
preview all eligible records.

```bash
uv run ody-mcp authorize-implementation \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision" \
  --record "$ody_record_id" \
  --baseline-commit "$ody_baseline_commit" \
  --allow src/ody_mcp --allow tests --prohibit docs \
  --exclude "Does not cover the MCP transport."
```

`--baseline-commit` records the commit the work starts from. At authorization
Ody resolves that commit in the project repository and fails if it does not
exist; a commit records committed content only, never uncommitted edits.
`--allow` and `--prohibit` record relative repository paths the work may and
must not touch; repeat either flag for multiple paths. `--prohibit` is the
path-level control and takes precedence over `--allow`. `--exclude` records a
human-readable statement of what the contract does not cover; it is not a path
pattern, receives no path validation or normalisation and is stored as
supplied. `--work-type` selects `behavior_implementation` (the default),
`refactor`, `infrastructure` or `investigation`. A behavior implementation
contract requires a baseline commit and at least one allowed path. Paths must
be relative, use forward slashes and cannot traverse upward; Ody normalises
them and refuses duplicates or a path listed as both allowed and prohibited.

Every authorization path captures the repository root, the resolved baseline
commit and the working-tree dirty state on the contract revision row (schema
15). A dirty working tree is refused by default; `--allow-dirty` authorizes
anyway and records the staged, unstaged and untracked paths as pre-existing at
authorization, including a working-tree content identifier for each path. That
snapshot is the mechanism a later scope check uses to separate the owner's
pre-existing edits from the implementer's. Drafting and revising a contract
while the tree is dirty remain allowed: refusal belongs to authorization, not
drafting. Rows written before schema 15 keep an unknown baseline rather than a
fabricated one.

A contract records the selected record revisions, the baseline commit, allowed
and prohibited paths, exclusion statements, assumptions, open questions and
work type.
The owner reviews those details, the scope digest and the acceptance criteria
before confirming. Share the resulting contract ID with the Implementation and
Quality Engineers. They can confirm which revisions it covers, which execution
scope was recorded and whether any revisions have been superseded.

### Authorizing a revised contract revision

`revise_implementation_contract` only stages the next contract revision as a
`draft`. A draft is not authorized scope. When the owner is ready, they
authorize that exact revision through the same interactive command, using the
contract ID and revision number:

```bash
uv run ody-mcp authorize-implementation \
  --state "$ody_state" --contract "$ody_contract_id" --revision "$ody_revision"
```

Add `--file <path>` with a rendered contract brief to check its contract id,
revision and digest before the prompt. A stale brief is refused naming both
digests and nothing is applied; a malformed or wrong-kind file fails with
`INVALID_ARGUMENT`. `--file` is not valid in `--proposal` mode. Without
`--file`, the command behaves exactly as before.

The command shows the contract ID, requested and current revision, state,
creation time, rationale and revision digest; the proposal ID, approval ID,
proposal revision and digest; the baseline commit, allowed and prohibited
paths, exclusion statements, assumptions, open questions, work type and every
scoped record with its kind, revision, title, statement and acceptance
criteria; the repository root, resolved baseline and current working-tree
state, plus any baseline already recorded on the revision row; and the full
validation result, including `eligible`, the graph revision it checked, every
issue with its category, severity, code and message, and a separate **Not
checked** section. It prints explicitly:
"Authorising captures the repository, resolved baseline commit and
working-tree state; it does not check a diff or restrict symbols."

The owner must confirm in an interactive terminal; the prompt defaults to
cancel and nothing is written on an empty answer, anything other than `y` or
`yes`, end-of-file or interrupt. The command refuses with exit code 1 and
"Nothing was changed." when the requested revision is not current, the
contract or revision cannot be loaded, or validation is not eligible; an
ineligible result lists the blocking issue codes and messages by name. If the
current revision is already authorized with the same digest, it prints the
existing attribution and reports that it is already authorized without
prompting. On confirmation the digest, current revision and attribution are
re-read and re-validated inside one `BEGIN IMMEDIATE` transaction, so
authorisation applies to the exact revision that was displayed and records the
graph revision without changing it. Re-authorising the same revision and
digest is an idempotent no-op; a different digest is an explicit mismatch.

The execution scope is **recorded at authorisation and checked on request**.
Authorization resolves the baseline and records the working tree, including
each pre-existing path's dirty categories and working-tree content identifier
when `--allow-dirty` is used; authorisation itself does not compare a diff.
`check_implementation_scope` performs that comparison against the working tree
or a candidate commit. It detects out-of-scope change; it does not prevent an
edit, and symbol-level restrictions are unsupported. Contract capture is a
snapshot at authorization: it does not continuously verify the commit or the
working tree
afterwards. Contracts authorized before schema v11 report `scope_recorded:
false` and keep their original scope digest; revisions authorized before schema
v15 report no captured repository, dirty state or capture time.

### Governance limitations

Ody records approvals and scope through the local owner workflow. Approver
names are local input, and Ody is not an authenticated or isolated security
boundary. The host and client determine which tools and files an agent can
access, so use the [OpenCode role permissions](.opencode/README.md#authority-boundaries)
alongside the Ody contract and review the scope for each checkpoint.

## MCP server and tools

Ody exposes **42 tools** over local stdio. The server uses the Python
`mcp` SDK and returns structured results. [Tool registration](src/ody_mcp/server.py)
Every tool, whether it reads or writes, the profiles that expose it, and its
principal failure are listed in the [tool inventory](docs/tool-inventory.md).

### Operating profiles

`serve --profile` selects how much of the tool surface the server exposes.
`full` is the default and exposes all 42 tools. The other profiles are
cumulative over `reader`:

| Profile | Tools | Adds |
| --- | --- | --- |
| `reader` | 28 | Read-only tools only. Excludes `validate_proposal`, which runs `BEGIN IMMEDIATE`. |
| `drafter` | 32 | `draft_change`, `revise_proposal`, `withdraw_proposal`, `validate_proposal`. |
| `implementer` | 35 | `record_implementation_evidence`, `revise_implementation_contract`, `register_implementation_candidate`, `start_implementation_checkpoint`, `record_implementation_checkpoint_update`, `attach_implementation_candidate`, `complete_implementation_checkpoint`. |
| `reviewer` | 31 | `record_implementation_review`, `record_review_finding`, `update_review_finding`. |
| `full` | 42 | Every registered tool. |

The store mode must match the profile: `reader` requires a read-only store and
every other profile requires a read-write store. A mismatch is a startup error
that names both the profile and the supplied store mode. A read-only store
opens SQLite with `mode=ro` and `PRAGMA query_only=ON`, and a write attempt
raises `ReadOnlyStoreError`.

Profiles restrict which tools the server exposes; they do **not** stop the same
OS account opening the database or editing files directly. This is a
cooperative boundary, not a security sandbox.

### Version and capability reporting

`get_project_summary` reports the running `ody_version`, an optional
`build_identity` taken from `ODY_BUILD_ID` or `ODY_BUILD_COMMIT`, and
`mcp_protocol_version` (populated over MCP and null on the CLI path). It also
returns a sorted `tool_inventory`, a `capabilities` map, `schema_version`,
`schema_status` (`current`, `upgrade_available`, `unsupported_older` or
`unsupported_newer`), `supported_schema_versions` (`minimum` and `current`) and
the `graph_revision`. The capability flags include `request_receipts`,
`implementation_evidence`, `implementation_contracts`, `contract_revisions`,
`contract_validation`, `contract_scope_check`, `implementation_candidates`,
`implementation_checkpoints`, `implementation_reviews`, `acceptance_readiness`,
`implementation_acceptance`, `engineering_handoff`, `proposal_withdrawal`,
`unicode_search`, `approval_preview`, `canonical_record_decoding`,
`impact_prioritisation` and `public_error_vocabulary`.

A client can compare these values with what it expects to detect an outdated
or incompatible server. Ody does not perform that comparison itself.

### Knowledge and impact (12 tools)

| Tool | Result |
| --- | --- |
| `get_project_summary` | Project identity, version and schema details, capabilities, and graph revision. |
| `get_engineering_handoff` | The bounded, read-only context a fresh session needs: project, approved context, contract freshness and validation, active checkpoint, candidate, derived verification, reviews for the candidate, recorded acceptance and its drift, blockers and available next actions. |
| `get_record` | Latest, exact, or as-of-graph-revision version of an engineering record. |
| `list_records` | Paginated records with an optional kind filter. |
| `search_records` | Unicode NFC, case-folded substring search across current record content; no tokenisation, stemming or ranking. |
| `get_record_history` | Recorded revisions of one record in order. |
| `get_record_provenance` | Applied proposal and recorded approval for a record revision, when available. |
| `get_relationships` | Active links to a record, optionally at an earlier graph revision. |
| `get_story` | A story with its requirements, behaviors, decisions, and relationships. |
| `get_story_graph` | Story context, Mermaid source, and verification status for a selected commit. |
| `analyze_impact` | Potentially affected records and the relationship paths to them. |
| `get_traceability_report` | Project-wide structural graph errors separated from advisory completeness findings; deterministic, read-only, one snapshot, never a gate, and only recorded observations count. |

### Engineering handoff

`get_engineering_handoff` is the intended way for a new session to start. It
returns ten sections in one read-only call: project identity and schema
status; the contract's bounded approved context; the selected contract with
derived freshness and validation; the active checkpoint with its most recent
events; the attached or latest candidate; derived verification for the scoped
behaviours; reviews recorded for the selected candidate; recorded owner
acceptance and its drift; blockers; and the next actions that are currently
available.

The handoff is an **index, not a dump**. It includes record titles, revisions
and acceptance-criterion ids, never record bodies. Lists are bounded — 25
scoped records, the last 10 checkpoint events, 25 paths and 8 next actions —
and every truncation reports how many entries were omitted. Every empty section
states why it is empty rather than disappearing.

A candidate makes review required. The handoff lists that candidate's reviews
(up to 10, with an omitted count), the total finding count, the number of
blocking findings that are still open or have a proposed resolution, and up to
10 open findings with an omitted count. Non-blocking open findings are listed
but never counted as blocking. When a candidate exists but no review is
recorded, the section says so; when no candidate exists, no review can be
recorded.

On schema 20 the acceptance section reports whether the current candidate is
accepted, with the acceptance id, accepting owner, acceptance time, pinned
candidate commit, and the acceptance drift state and reasons. When a candidate
exists but has not been accepted, it says the candidate has not been accepted
and that acceptance is recorded separately through the interactive
`accept-implementation` command. When no candidate exists, it says there is
nothing to accept yet; below schema 20 it names the schema limitation. Checkpoint
completion is never reported as acceptance.

Without a contract id, the handoff selects the most recently authorized
contract that has a non-terminal checkpoint, otherwise the most recently
authorized contract. Authorization time sorts newest first with nulls last, and
ties break on contract id ascending. An explicit contract id selects that
contract's highest authorized revision, or its current revision when none is
authorized. Everything is assembled inside one `BEGIN` snapshot, and the call
writes nothing to the database or the repository.

The active checkpoint is scoped to the selected authorised contract revision. A
non-terminal checkpoint under a different, no-longer-authorised revision is
surfaced as a `CHECKPOINT_UNDER_OTHER_REVISION` blocker and a
`resolve_stale_revision_checkpoint` next action marked unavailable, so a fresh
session does not resume superseded scope by accident. The handoff never
auto-closes or auto-supersedes such a checkpoint; resolving it is an owner
decision.

`search_records` normalises both stored text and the query to NFC and applies
`casefold`, then performs a substring test. Composed and decomposed spellings
of the same text match. It does not tokenise, stem, rank or strip diacritics.

`get_record` accepts either `revision` or `at_graph_revision`, not both;
supplying both is rejected as an invalid argument.

### Proposals (8 tools)

| Tool | Result |
| --- | --- |
| `draft_change` | Saves the first revision of a draft proposal. |
| `revise_proposal` | Appends a revision to an existing draft. |
| `withdraw_proposal` | Abandons a draft proposal with attribution and time; not record retirement. |
| `get_proposal` | A requested revision with its digest, base graph revision, and any approval. |
| `list_proposals` | Paginated proposals with an optional status filter. |
| `get_proposal_history` | Metadata, status and digests for the saved revisions of a proposal. |
| `compare_proposal_revisions` | Differences in metadata, operations, open questions, and ordering. |
| `validate_proposal` | Applicability and approval eligibility for an exact revision. |

Withdrawal is ordinary draft management, not an owner-authority operation. It
changes only a draft proposal's lifecycle state, records who withdrew it and
when (with an optional reason), and leaves every revision, digest, engineering
record and the graph revision untouched. Withdrawn proposals cannot be revised
or approved, and repeating the call returns the existing withdrawal. Withdrawing
a draft is **not** record retirement: no engineering knowledge is retired or
deleted.

### Implementation evidence (2 tools)

| Tool | Result |
| --- | --- |
| `record_implementation_evidence` | Appends authorized source and verification references for an exact record revision and commit. |
| `list_implementation_evidence` | Lists observations by record revision, optionally filtered to a full commit hash. |

Supply `confirmed=true` after obtaining authorization to record evidence.
Each entry can include the check, outcome, summary, test paths, and references.
A retry with the same ID and content returns the original observation.

### Implementation contracts (6 tools)

| Tool | Result |
| --- | --- |
| `list_implementation_contracts` | Each contract's current revision document for an applied proposal, whatever its state. |
| `get_implementation_contract` | An authorized revision's scope and derived freshness, with verification status when supplied a full commit hash. |
| `get_implementation_contract_history` | Every revision of a contract with its number, state, digest, creation time, rationale and whether it is current. |
| `validate_implementation_contract` | Read-only check of one revision's structural integrity, engineering binding, scope completeness and derived freshness, with explicit not-checked boundaries. |
| `revise_implementation_contract` | Stage the next contract revision as a draft. It never authorizes work. |
| `check_implementation_scope` | Compare changed paths with the authorized path scope and report authorized, unauthorized and unsupported changes with a verdict. Read-only detection, not prevention. |

A contract keeps every revision. Revision 1 is the originally authorized
contract; an owner-created revision starts as `draft` and is not authorized
scope. A revision has exactly one of four states: `draft`, `authorized`,
`revoked` or `superseded`. A draft revision cannot authorize work: scope
loading, evidence recording and `get_implementation_contract` keep using the
latest `authorized` revision until the owner authorizes the draft. Revising is
refused while a previous draft is still awaiting authorization, and the
expected revision must be current. `get_implementation_contract` returns the
highest authorized revision when no revision is requested, or one exact
revision when addressed by number; a revoked or superseded revision remains
readable by number and reports its history. Every revision stores the same
implementation-contract document; only the revision state distinguishes them.
A scope-shaped draft written by the previous release is rejected by revision
as not storing a contract document rather than being rewritten.

`list_implementation_contracts` lists every contract saved for the applied
proposal and returns the document of each contract's current revision, whatever
state that revision is in: `authorized`, `draft`, `revoked` or `superseded`. One
contract's state never prevents the other contracts from being listed. The list
item does not carry state; read it with `get_implementation_contract` or
`get_implementation_contract_history`. Ordering is by scope digest, with the
usual `limit` and `offset`.

A draft revision can be authorized by the owner through the interactive CLI.
No MCP tool can authorize a revision; `revise_implementation_contract` always
creates a draft. From schema v13 each revision carries its own `authorized_by`,
`authorized_at` and `authorized_graph_revision`, reported per revision by
`get_implementation_contract_history` and `get_implementation_contract`. A
revised revision does not inherit revision 1's attribution, even though its
stored payload may still carry the values copied when the draft was staged.
Revision 1's attribution was backfilled from its payload without changing the
payload or digest.

#### Supersession and revocation

Supersession is automatic. When the owner authorizes a revised draft, the
previously authorized revision of that contract becomes `superseded` and
records `superseded_by_revision` in the same transaction, so a contract has at
most one `authorized` revision. Re-authorising an already authorized revision
remains an idempotent no-op and writes no supersession.

Revocation is a separate owner-only transition. It is terminal-gated: the
owner runs it in an interactive terminal and supplies a non-empty reason.

```bash
uv run ody-mcp revoke-implementation \
  --state "$ody_state" --contract "$ody_contract_id" --revision "$ody_revision" \
  --reason "The revised plan replaces this scope."
```

The command shows the contract ID, revision, current state, scoped record IDs
and revisions, the revision's authorisation attribution and the reason being
recorded, and prints explicitly that revocation records a state transition and
deletes nothing. The prompt defaults to cancel; an empty answer, anything other
than `y`/`yes`, end-of-file or interrupt changes nothing. No transaction is
held while waiting for input. Revocation writes `revoked_by`, `revoked_at`,
`revocation_reason` and `state='revoked'` atomically, and never changes the
revision payload, digest, prior authorisation attribution, evidence,
checkpoints, records, relationships, proposals or the graph revision.
Repeating the same revocation with the same reason is a no-op; a different
reason is refused. Revoking a `draft` or `superseded` revision is refused.

Both transitions preserve history, attribution and evidence. A revoked or
superseded revision cannot authorize scope, accept contract-scoped evidence or
be authorized again, and freshness reports `AUTHORIZATION_REVOKED` or
`AUTHORIZATION_SUPERSEDED` at `stale` severity. Contract-scoped evidence refused
because the addressing revision is superseded or revoked says so explicitly,
naming the state and revision, and the superseding revision, revoker or reason
where recorded. **No MCP tool can revoke or supersede a contract revision.**

For contract-based verification, record evidence with the `contract_id` and
the behavior's checked `verification.acceptance_criterion_ids`. The report
uses evidence scoped to that contract and commit. Its status follows the same
derived vocabulary and coverage arithmetic as the story graph: `verified`
requires a passing observation for every acceptance criterion of every behavior
in scope at the exact record revision and commit, a requirement needs one
applicable passing observation, and failed or blocked observations take
precedence. Uncovered criteria are reported separately.

#### Contract validation

`validate_implementation_contract` answers whether a contract revision is
still valid and implementable without changing anything. It checks that the
contract and requested revision exist, that the stored document decodes and
matches its digest and identity, that the revision is current and
`authorized`, that the recorded proposal approval still matches the contract's
lineage, that scoped record revisions still exist and remain current, that a
behavior implementation contract scopes at least one behavior, that
constraining decisions have not changed since authorization, that every
contracted acceptance criterion belongs to the scoped behavior revision, and
that the scope records allowed paths, a valid baseline commit and no
unresolved open questions. Open questions carry no blocking flag, so every
entry is treated as blocking.

Every result also lists what was not checked by this validation: baseline commit
existence and repository identity at validation time, diff scope and
allowed/prohibited path enforcement, required verification specifications and
per-criterion coverage by checks, and symbol-level restrictions, which are not
supported. Diff scope and path evaluation has a separate real evaluation path:
call `check_implementation_scope` to compare the authorized contract with the
working tree or a candidate commit. These `not_checked` findings never make a
contract ineligible. `eligible` means that no known blocker was found, not that
the contract has been verified as safe to proceed. The structural baseline
checks read the captured column first and fall back to the payload only where
no captured baseline exists, such as rows written before schema 15.

#### Scope checking

`check_implementation_scope(contract_id, revision, candidate_commit=None,
include_untracked=True)` compares observed changed paths with the allowed and
prohibited paths recorded in one authorized contract revision. It is read-only:
it writes no row, does not advance the graph revision and does not modify the
repository. It **detects** out-of-scope change; it does **not** prevent it. Ody
has no host hook or edit-time blocker, so an agent can still make an
out-of-scope edit. What the check does is report that the edit happened.

Repository-relative paths and patterns are normalised to forward-slash form.
Absolute paths and `..` segments are rejected. The match rules are:

- A pattern ending in `/` matches that directory and everything beneath it:
  `src/api/` matches `src/api/x.py` and `src/api/deep/y.py`, but not
  `src/apis/x.py`.
- A pattern containing `*`, `?` or `[` is matched with `fnmatch` against the
  full relative path.
- Any other pattern is an exact path match.

Prohibited paths take precedence over allowed paths. A path that matches both
is unauthorized and the reason is `prohibited`. An empty allowed-path set
allows nothing; it is never treated as "everything is allowed".

Every changed path is classified, including both sides of a rename and both
paths of a copy. A rename from an allowed path into a prohibited path reports
the source as authorized and the target as unauthorized with reason
`prohibited`, and each unauthorized entry names the failing `side` (`source` or
`target`). When comparing with the working tree, untracked files are included
by default, so a new file outside the allowed paths is unauthorized; pass
`include_untracked=false` to compare only tracked paths. A new directory is not
reported itself; its files are.

Paths that were already dirty when the revision was authorized are subtracted
only when comparing with the working tree, because the recorded dirty facts
describe the working tree. A path is ignored only when both hold: its current
dirty categories are a non-empty subset of the categories recorded for it at
authorization, and its current working-tree content identifier equals the one
recorded. Content is compared, not modification time, so identical bytes
rewritten are still excluded while a real content change is reported. A path
that gains a category — an untracked file becomes staged, or an unstaged
modification also becomes staged — is reported. A recorded path that is now
missing is reported too, including a deleted untracked file that Git does not
list in the diff; a path that was already absent at authorization and is still
absent stays excluded. These cases use the unauthorized reasons
`pre_existing_modified` and `pre_existing_missing`; a prohibited path keeps
reason `prohibited`. A pre-existing path that changed never lands in
`authorized_paths`. A recorded path that still exists but has no recorded
content identifier — for example a row written before content identifiers
existed — is reported rather than silently excluded. A path that was already
absent at authorisation and is still absent stays excluded. In
candidate-commit mode the pre-existing working-tree dirt is not
subtracted: classification is by allowed and prohibited paths exactly as
before, so an allowed path is authorized and anything else is `not_allowed` or
`prohibited`. A commit is the candidate artifact, and committing a path that was
dirty at authorization is a change relative to the baseline.

A `candidate_commit` compares the baseline commit to that commit only and
ignores the working tree. Ody verifies that the candidate resolves and that the
baseline is its ancestor. Without a candidate commit the comparison is against
the working tree, including untracked paths by default.

An unchecked result is never presented as clean. The result is
`checked=false`, `verdict=unchecked`, with a structured reason when the
repository root is absent or no longer resolves (`REPOSITORY_UNKNOWN`), the
revision records no baseline commit (`BASELINE_UNKNOWN`), the baseline commit no
longer exists (`BASELINE_COMMIT_MISSING`), a supplied candidate does not resolve
(`CANDIDATE_COMMIT_MISSING`), or the baseline is not an ancestor of the
candidate (`BASELINE_NOT_ANCESTOR`).

Changes involving a submodule pointer or an unusual Git mode are listed under
`unsupported` and are never counted as authorized; any unsupported path makes
the verdict `violations` rather than `clean`. A path that cannot be normalised
is treated the same way. Symbol-level restrictions are not supported: the check
judges paths, not the symbols inside a file.

#### Contract freshness

`get_implementation_contract` and `validate_implementation_contract` report a
derived `freshness` object with a `state` and an ordered tuple of structured
`reasons`. It answers whether the recorded contract still describes the
engineering knowledge it was authorized against.

The states and their precedence are:

| State | Meaning |
| --- | --- |
| `stale` | At least one `stale` reason exists. The contract no longer matches the knowledge it was authorized against. |
| `review_required` | No `stale` reason exists, but at least one `review_required` reason needs human review. |
| `fresh` | Neither `stale` nor `review_required` reasons exist. |

`not_checked` reasons never affect the state. Each state and severity is
reported per reason. The reason codes are:

| Reason code | Severity |
| --- | --- |
| `AUTHORIZATION_REVOKED` | `stale` |
| `AUTHORIZATION_SUPERSEDED` | `stale` |
| `SCOPED_RECORD_MISSING` | `stale` |
| `SCOPED_RECORD_SUPERSEDED` | `stale` |
| `CONSTRAINING_DECISION_CHANGED` | `review_required` |
| `INCIDENT_RELATIONSHIP_RETIRED` | `review_required` |
| `SCOPE_ACCEPTANCE_CRITERIA_CHANGED` | `review_required` |
| `LEGACY_GRAPH_ATTRIBUTION` | `review_required` |
| `REPOSITORY_BASELINE_UNCHECKED` | `review_required` |
| `BASELINE_COMMIT_EXISTENCE_UNCHECKED` | `review_required` |
| `VERIFICATION_COVERAGE_UNCHECKED` | `not_checked` |

Freshness is **derived on every read and never stored**. Evaluating it does
not change the graph revision, does not write any row, and cannot make a
contract stale by itself. The baseline is the contract's
`authorized_graph_revision`, not a proposal's base graph revision.

Only change connected to the contract affects freshness. A scoped record that
was revised after authorization is `stale`, and a scoped record that no longer
exists or decodes is `stale`. A constraining decision that changed, a
relationship incident to the scope that was retired after authorization, or
changed acceptance criteria on a scoped behavior requires review. An unrelated
record, decision or relationship change does not affect freshness, even though
it advances the graph revision. Attention is scoped the same way as proposal
staleness: it follows the records, decisions and relationships the contract
actually references.

The recorded repository baseline is re-checked on every read. Two reasons
report when that baseline cannot be established, and both require review:

- `REPOSITORY_BASELINE_UNCHECKED` (`review_required`): the revision has no
  captured baseline, no repository root, an unknown dirty state, or a recorded
  repository root that no longer resolves to a Git worktree. An unknown
  baseline is **never** clean.
- `BASELINE_COMMIT_EXISTENCE_UNCHECKED` (`review_required`): the repository
  resolves but the recorded baseline commit is absent or no longer exists.
- `VERIFICATION_COVERAGE_UNCHECKED` (`not_checked`): verification coverage is
  not yet checked (Phase 5). This reason never changes the state.

`get_implementation_contract` keeps the legacy `state` field (`stale` or
`authorized`) and `superseded_record_ids`, both derived from the same
freshness result, and adds the exact `revision_state` (`draft`, `authorized`,
`revoked` or `superseded`) plus any revocation or supersession attribution.
A revoked or superseded revision therefore reports `state: stale` alongside
its explicit `revision_state`. `validate_implementation_contract` returns the
same `freshness` object for the same revision. Changed acceptance criteria,
retired incident relationships and legacy graph attribution are visible
through `freshness` but do not block eligibility; superseded or missing scoped
records and a changed constraining decision remain blocking `error` issues.

### Implementation candidates (2 tools)

| Tool | Result |
| --- | --- |
| `register_implementation_candidate` | Resolve and store one immutable commit under an exact contract revision, with the scope verdict computed at that commit. |
| `get_implementation_candidate` | Read one stored candidate and verify its digest. |

A candidate is **one immutable commit** under one exact contract revision. A
branch, tag, `HEAD`, other symbolic ref or dirty working tree is **not** a
candidate, because each of those is mutable and would stop describing the same
code. Registration resolves a full or abbreviated hexadecimal object name to
the full commit and stores that full commit. An unknown commit is refused as
`COMMIT_NOT_FOUND`, and a commit that does not descend from the contract's
baseline is refused because it does not describe this implementation.

The scope verdict is computed at that exact commit and stored with the
candidate: `clean`, `violations` or `unchecked`. A candidate with violations is
**recorded, not refused**, so the owner and reviewer see the out-of-scope paths
instead of losing the fact that they were tried. The stored summary is bounded
to 200 unique unauthorized paths and reports how many more were omitted; it
never treats omitted paths as clean. The candidate's digest covers every
stored field, so a row can be verified without trusting the database.

Candidates are append-only. Registration never updates or deletes a candidate,
and later calls never revisit an existing candidate's scope verdict. A new
candidate inherits nothing from a prior candidate, so changing the candidate
makes earlier candidate-scoped evidence and reviews inapplicable. Reviews bind
to the specific candidate and do not transfer. Verification is still not
candidate-scoped; a review now is.

### Implementation reviews (5 tools)

| Tool | Result |
| --- | --- |
| `record_implementation_review` | Record one review bound to an exact candidate and its contract revision. |
| `record_review_finding` | Append one finding with severity, blocking flag, subject, expected and actual behaviour, and evidence references. |
| `update_review_finding` | Move one finding through its lifecycle with attribution. |
| `get_implementation_review` | Read one review with its findings in sequence order. |
| `list_review_findings` | List one candidate's findings, optionally filtered by status. |

A review binds to **one exact candidate** and does not transfer to a new
candidate. It records a review type (`correctness`, `architecture`, `tests`,
`security`, `maintainability` or `usability`), the reviewer, notes and the time.
Recording a review is **not** owner acceptance and does not authorise
implementation.

Findings are append-only and never deleted. Each records a severity
(`critical`, `high`, `medium`, `low` or `advisory`), a blocking flag, a subject
(`record`, `criterion`, `file`, `symbol`, `evidence` or `other`), the expected
and actual behaviour, an optional reproduction and opaque evidence references.
The server assigns the sequence number contiguously from 1.

A finding moves through this lifecycle:

- `open → resolution_proposed` (`propose_resolution`), recording who proposed it
  and when.
- `resolution_proposed → open` (`withdraw_resolution`), clearing the proposal
  attribution.
- `resolution_proposed → resolved` (`resolve`), recording who closed it.
- `open → accepted_risk` (`accept_risk`), requiring a non-empty reason and
  scope and recording an optional review date.
- `open → not_applicable` (`mark_not_applicable`).

`resolved`, `accepted_risk` and `not_applicable` are terminal: every later
action is refused. A blocking finding that is still `open` or
`resolution_proposed` blocks acceptance readiness. A finding cannot be resolved
by the person who raised it or proposed its resolution. Names are
unauthenticated local input, so that rule is cooperative, not a security
boundary. Acceptance readiness consumes these findings (below); the owner may
also explicitly accept a named blocking finding as a risk in
`accept-implementation`. Recording a review is not acceptance.

### Acceptance readiness (1 tool)

| Tool | Result |
| --- | --- |
| `get_acceptance_readiness` | Derived blocking, advisory and not-checked conditions for one candidate, with its drift observation. |

`get_acceptance_readiness` answers one bounded question: does any **known**
blocker stand between this candidate and an acceptance decision? It derives
everything from facts that are already recorded — the contract revision's
lifecycle, derived contract freshness, the candidate's stored scope verdict,
derived verification coverage, reviews and findings. It does not re-run the
scope check, recompute verification differently, or execute the tests. Reading
it writes nothing and never changes the graph revision.

`eligible` is true only when `blocking` is empty. Eligibility means **no known
blocker was found**; it does **not** mean the work is correct. The result carries
that statement directly.

Blocking codes, each reported once per affected subject:

- `CONTRACT_NOT_AUTHORIZED` — the candidate's contract revision is still a draft.
- `CONTRACT_REVOKED` / `CONTRACT_SUPERSEDED` — the revision no longer authorizes
  work. A revoked or superseded revision reports this code once, not an extra
  freshness code for the same fact.
- `CONTRACT_FRESHNESS_STALE` — an authorized revision's pinned facts are stale.
- `SCOPE_VIOLATIONS` / `SCOPE_UNCHECKED` — the stored scope verdict is
  `violations` or `unchecked`.
- `CRITERIA_UNCOVERED` — a scoped behaviour criterion has no passing observation
  at the candidate commit.
- `VERIFICATION_FAILED` / `VERIFICATION_BLOCKED` — a recorded observation for a
  scoped behaviour failed or was blocked.
- `EVIDENCE_MISSING` — a scoped behaviour has no observations at all. Criterion
  coverage is suppressed for that behaviour so the same absence is not reported
  twice.
- `BLOCKING_FINDINGS_OPEN` — a blocking finding is still `open` or
  `resolution_proposed`.
- `REVIEW_MISSING` — no review is recorded for the candidate.
- `BASELINE_UNKNOWN` — the contract revision has no captured baseline.

Advisory codes never affect eligibility:

- `CRITERIA_PARTIALLY_COVERED` — at least one criterion is covered and at least
  one is not.
- `NON_BLOCKING_FINDINGS_OPEN` — a non-blocking finding is still open.
- `CONTRACT_FRESHNESS_REVIEW_REQUIRED` — connected content changed, so the
  contract should be reviewed, but no pinned fact is reported stale.

Three `not_checked` entries are always present and never affect eligibility. They
state the boundary of the result: Ody did not execute tests, scans or builds
(`ODY_DID_NOT_EXECUTE_CHECKS`); evidence provenance is asserted by the caller
rather than independently observed (`EVIDENCE_PROVENANCE_CALLER_ASSERTED`); and
approver and reviewer names are unauthenticated local input
(`IDENTITIES_UNAUTHENTICATED`).

Each result also carries **candidate drift**, evaluated with the facts the
readiness result already loaded:

- `current` — no pinned fact is reported changed. Unrelated graph activity is
  ignored.
- `review_required` — a connected fact needs review: a constraining decision
  changed, an incident relationship was retired, or the recorded repository can
  no longer be resolved.
- `stale` — a pinned fact no longer holds: authorization was revoked or
  superseded, a scoped record revision was superseded or is missing, or the
  candidate commit no longer exists.

Drift is read-only and never changes eligibility. It reports why a previously
accepted unit may need to be revisited. Revisiting accepted work means creating a
**new authorized contract revision** and a new candidate; there is no reopening
object and no mutation of the accepted record.

When an acceptance exists for the candidate, the same result includes
`acceptance_drift`, computed against the facts the acceptance pinned rather than
against the contract's current facts:

- `current` — the pinned scoped record revisions still hold, the contract
  revision is still authorized, and the accepted candidate commit still resolves.
- `review_required` — the recorded repository can no longer be resolved, so the
  candidate commit cannot be checked.
- `stale` — a pinned scoped record revision moved or is missing, the contract
  revision was revoked or superseded, or the accepted candidate commit no longer
  resolves.

`acceptance_drift` is derived data. It is not stored, it never changes
eligibility, and it is not part of the readiness digest.

### Implementation acceptance

`ody-mcp accept-implementation --state <db> --candidate <id>` is the only path
that records owner acceptance. It requires an interactive terminal, shows the
project, contract revision, candidate commit, baseline, scoped records with
their revisions, every behaviour statement and acceptance criterion, derived
verification status per behaviour with uncovered criteria, every finding with
its severity, blocking flag and status, each risk the owner names, the complete
readiness result including `blocking`, `advisory` and `not_checked`, and this
statement:

> Acceptance is the owner's judgement about this exact candidate and does not
> mean the code is correct.

Readiness eligibility is necessary but not sufficient. The command recomputes
readiness inside the same transaction that inserts the acceptance, so a decision
previewed against one set of facts cannot be recorded against another.
Confirmation defaults to cancel; empty input, anything other than `y`, EOF and
interrupt change nothing. No transaction is held while the prompt waits.

Accepting a risk with `--accept-risk <finding id>` waives **only**
`BLOCKING_FINDINGS_OPEN` for that exact finding id. It waives no other blocking
condition, and a second unaccepted blocking finding still blocks.

The accepted row pins the candidate commit, the baseline commit, the contract
revision's scope digest, the scoped record ids and revisions, the verification
status and uncovered criteria per scoped behaviour, and every blocking finding
with the status it held at acceptance. It also stores the accepted-risk finding
ids, the note, the accepting owner and time, and a digest over every stored
field. The readiness digest covers the readiness facts and drift but excludes
the check time and `acceptance_drift`, so it can be recomputed after an
acceptance exists.

Acceptance is append-only and one-per-candidate: there is no update or delete
path. Re-accepting the same candidate with the same pinned facts and digest is a
no-op that returns the existing record; different pinned facts raise an explicit
conflict. Acceptance changes no other table and not `graph_revision`. It also
does not mean the code is correct: Ody did not run the tests, scans or builds,
evidence provenance is caller-asserted and names are unauthenticated local input.

`acceptance_drift` reports whether the pinned facts still hold. Revisiting
accepted work uses that drift plus a **new authorized contract revision** and a
new candidate. There is no reopening object.

### Implementation checkpoints (6 tools)

| Tool | Result |
| --- | --- |
| `start_implementation_checkpoint` | Start a proposed checkpoint carrying a plan for the owner to approve. |
| `record_implementation_checkpoint_update` | Append one lifecycle event and perform its status transition atomically. |
| `attach_implementation_candidate` | Attach a candidate that belongs to the same contract and revision, moving the checkpoint to `candidate_ready`. |
| `complete_implementation_checkpoint` | Record that the implementer finished, with a required summary appended as a final note event. |
| `get_implementation_checkpoint` | Read one checkpoint with its ordered, append-only events. |
| `list_implementation_checkpoints` | List checkpoints for a contract, optionally filtered by status. |

A checkpoint is **one coherent unit of authorised work**, not a log of every
code edit. It records an objective, one exact contract revision, a structured
plan, a lifecycle status, appended events and an attached candidate. A
checkpoint starts `proposed`. At most one checkpoint per contract revision may
be non-terminal (`proposed`, `open`, `in_progress`, `blocked` or
`candidate_ready`); starting a second is refused and names the active
checkpoint.

Starting requires an authorized, non-revoked, non-superseded contract revision
with a captured baseline and a structured plan: approach, responsibilities,
files, functions, new concepts, exclusions, decisions needed, acceptance checks
and risks. A `behavior_implementation` plan must name at least one file and one
check, and every check criterion and non-empty `proves` target must belong to a
scoped behavior. A candidate can be attached only when it belongs to the same
contract and contract revision; a mismatch is refused. A proposed checkpoint
accepts no agent events. Only `ody-mcp approve-checkpoint`, run interactively by
the owner, moves `proposed → open`; it records the approver and time and changes
nothing else. Permitted transitions after that are `open → in_progress`,
`in_progress → blocked`, `blocked → in_progress`, `in_progress →
candidate_ready` (only by attaching a candidate), `candidate_ready →
in_progress`, `candidate_ready → completed` and `in_progress → completed`. Every
other transition is refused and names the current and attempted status.

`ody-mcp brief` renders the stored plan as a generated Markdown brief at
`.ody/checkpoints/checkpoint-<id>-brief.md`, or wherever `--out` points. The
brief is derived output, not source: `.ody/checkpoints/` is gitignored, and so
are the derived `.ody/reports/`, `.ody/status.md` and `.ody/traceability.md`
paths. `.ody/` is not ignored wholesale, so `.ody/proposals/` keeps its existing
entry and any future intentionally committed `.ody/` content is unaffected.
One combined section, `## How it behaves and how we prove it`, prints each
acceptance check exactly once: its given/when/then, the acceptance criterion it
proves with the criterion id in parentheses, and the command that runs it.
Check sub-headings use the check's own name when supplied, otherwise a
`Check <n>` ordinal, never a bare criterion UUID; an unresolvable criterion is
reported as `<unresolved criterion>` with its id rather than failing the render.
Plan text is validated when the plan is created: a newline, tab, or other C0/C1
control character is rejected, so a plan value cannot fabricate Markdown
structure in the generated document. Every value substituted into the document
is single-line: checkpoint title and objective are validated when created and
re-checked when rendering, and owner-supplied scope statements (exclusions,
assumptions, open questions) are validated when the scope is recorded. A stored
value that predates this validation is refused at render time rather than
rendered. The brief's front matter records the
sha256 digest of the canonical plan JSON. Once a brief exists,
`approve-checkpoint --file <path>` refuses to prompt when the file's digest no
longer matches the stored plan, naming both digests, so approval binds to the
recorded plan rather than to edited prose. Approving without `--file` is
unchanged.

`approve` accepts the same `--file` pattern for a proposal brief. It checks the
brief's `kind`, proposal id, revision and digest before prompting and refuses a
stale file naming both digests. [Decision briefs](#decision-briefs) explains
the proposal and contract documents.

### Decision briefs

`ody-mcp proposal-brief` renders one exact proposal revision as a generated
Markdown brief at `.ody/proposals/proposal-<id>-r<n>.md`, or wherever `--out`
points. It shows what the revision changes, the full text of every created or
revised record, relationship additions and retirements, open questions and a
one-line readiness verdict with every blocking issue. `ody-mcp contract-brief`
does the same for one contract revision at `.ody/contracts/contract-<id>-r<n>.md`:
the scoped records, the behaviour the work must satisfy, the active decisions
that constrain it, the exact scope being authorised, how the revision will be
checked and what it does not check. Both are read-only and write nothing except
the document. `.ody/proposals/` and `.ody/contracts/` are gitignored.

Each brief's front matter records the proposal digest or contract revision
digest. `approve --file <path>` and
`authorize-implementation --contract <id> --revision <n> --file <path>` verify
that digest before prompting: a stale file is refused with both digests named
and nothing is applied, and a malformed or wrong-kind file fails with
`INVALID_ARGUMENT`. Without `--file`, both commands behave exactly as before.
Record text is reproduced in full and marked as verbatim, never truncated;
composed prose keeps the two-line limit. Both briefs allow a body of 20-140
lines, while the checkpoint brief keeps 30-90. The approval or authorisation
still binds to the recorded revision and digest, not to the file.

### Generated reports

Three further commands render derived Markdown documents. `ody-mcp report`
writes a checkpoint report to `.ody/reports/checkpoint-<id>-report.md`,
`ody-mcp status-report` writes the engineering handoff as `.ody/status.md`, and
`ody-mcp traceability-report` writes the traceability report as
`.ody/traceability.md`; each accepts `--out` to choose another path. They are
derived output, regenerated from recorded state rather than edited, and
`.ody/reports/`, `.ody/status.md` and `.ody/traceability.md` are gitignored.

All generated documents share one writer and the same core format rules: no
tables, no line over 100 characters, exactly one trailing newline, and an
atomic write that leaves no file when rendering fails. Body bounds are
per document: 30-90 lines for the checkpoint brief and 20-140 for the proposal
and contract briefs. The proposal brief's revision blocks pair each changed
field as `was`/`now`, name unchanged fields once and print each acceptance
criterion once, labelled unchanged, changed, added or removed; wrapped
messages use an indented continuation rather than a second bullet. The
checkpoint report states what was built, what ran, results against
the plan, scope, what is still open, a `## Review` section listing the
candidate's findings and an `## Acceptance` section stating whether the exact
candidate was accepted, by whom, when and its current acceptance drift. It uses
only recorded evidence, the stored scope verdict, recorded reviews and a
recorded acceptance; it never attributes a change from event prose. The status
document projects the handoff; the traceability document keeps structural
errors separate from completeness advisories. None of these documents records
acceptance or approval, and none changes the engineering graph. Acceptance is
recorded only through the owner CLI, and drift is reported by readiness and by
the checkpoint report when an acceptance exists.

Checkpoints created before schema 18 record that no structured plan was
captured. That placeholder is honest, not a fabricated plan, and such a legacy
checkpoint cannot satisfy the behaviour-contract files and checks rule.

The event kinds are `progress`, `blocker`, `blocker_resolved`,
`candidate_attached`, `verification_recorded` and `note`. Events are
append-only: no public operation edits or deletes an event, sequence numbers
are assigned by the server contiguously from 1, and no operation deletes a
checkpoint. A completed checkpoint accepts no further events.

**Completion is not acceptance.** `completed` means the implementer finished
the unit of work. It does not mean the owner accepted it. Acceptance is a
separate owner decision recorded by `accept-implementation` against one exact
candidate.

## Not yet implemented

The following capabilities are not implemented, and nothing in this README
should be read as claiming they are:

- Mechanical prevention of edits outside an implementation contract scope.
  `check_implementation_scope` **detects** out-of-scope change against the
  working tree or a candidate commit; it does not **prevent** an edit. There is
  no host hook and no edit-time blocking, and symbol-level restrictions are not
  supported. Detection is not prevention.
- Record retirement. The `retire_record` change operation is not implemented;
  no supported path retires an engineering record today.
- Managed role administration beyond the built-in launch profiles. The five
  profiles are selected at launch with `serve --profile`; there is no persistent
  role store or per-tool identity check beyond that cooperative boundary.

## Development

Run the checks from the repository root. [Engineering guidelines](AGENTS.md)

```bash
uv run pytest
uv run ruff check .
```

### Project layout

| Where | What lives there |
| --- | --- |
| [`src/ody_mcp/domain/`](src/ody_mcp/domain/) | Requirements, stories, behaviors, decisions, proposals, and contract types. |
| [`src/ody_mcp/application/`](src/ody_mcp/application/) | Knowledge queries, proposals, impact analysis, and verification reports. |
| [`store.py`](src/ody_mcp/store.py) and [`migrations.py`](src/ody_mcp/migrations.py) | SQLite project state and versioned schema upgrades. |
| [`server.py`](src/ody_mcp/server.py) and [`cli.py`](src/ody_mcp/cli.py) | MCP registration and command-line entry points. |
| [`.opencode/`](.opencode/) and [`tests/`](tests/) | Reusable workflow configuration and automated checks. |

## Adding tools

1. Implement the query or operation in the appropriate application or storage
   module.
2. Add the new tool name to `src/ody_mcp/profiles.py` and include it in the
   profiles that should expose it. Startup refuses a tool that is registered but
   missing from the manifest, or a manifest entry with no registered tool.
3. Register it inside `build_server(store)` with type hints and a concise
   docstring. Return a Pydantic model for structured results.
4. Test the behavior on a temporary project database and check registration
   with the MCP client's `list_tools()`. Restart the server to test the updated
   tool catalog in the client.
