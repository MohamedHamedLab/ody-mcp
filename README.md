# Ody MCP

Ody helps an engineering team turn requirements into stories and small,
reviewable checkpoints. The graph connects requirements, behaviors, and
decisions. The delivery ledger records the plan the owner approved, the
Git commit the team reviewed, and the evidence supporting acceptance.

## Start from a requirement

1. Run `/ody/start` in OpenCode with a requirement file or pasted text.
2. Review the story outcomes and checkpoint order. Use `/ody/checkpoint`
   to prepare the next detailed plan.
3. Use `/ody/approve` to see the exact interactive owner command. Approve
   the story and the checkpoint scope before requesting a build.
4. Use `/ody/build` to build the approved checkpoint and attach observed
   tests to the exact Git candidate.
5. Use `/ody/review` and `/ody/accept` to inspect evidence and record the
   owner's decision. Use `/ody/resume` to recover the next action in a fresh chat.
6. Use `/ody/pr` after the story's end-to-end check. Check the reviewed head and
   CI with `/ody/merge` before authorizing a merge.

The agent instructions, story and checkpoint templates, and OpenCode commands
live under [.opencode](.opencode/). Register Ody with the workspace's MCP client
and give each agent the profile and permissions appropriate to its role.

## Run locally

Use Python 3.12 or later and uv.

```sh
uv sync --locked
uv run ody-mcp init --project <project-path> --state <database-path>
uv run ody-mcp serve --project <project-path> --state <database-path> --board
```

The board opens on loopback. Use **Stories** for native checkpoint status,
**Story graph** for recorded relationships, and **Delivery files** to inspect
a consumer project's Markdown delivery records. The board is read-only. The
equivalent terminal views are `handoff`, `story-graph`, `status-report`, and
`traceability-report`.

Use the `reader` profile for read-only clients. Other profiles expose story
drafting, implementation evidence, and review actions according to their roles.
The [tool inventory](docs/tool-inventory.md) lists the active MCP tools.
Owner approval and acceptance remain interactive CLI actions.

## Upgrade

Back up the database and run `uv run ody-mcp migrate --state <database-path>`.
The migration preserves earlier records and contracts. New stories and
checkpoints use native story approvals and contracts. Existing Markdown
approvals remain visible in the file-based board and handoff. The upgrade does
not manufacture native approvals or Git evidence for them.

## Verify

```sh
uv run ruff check src tests
uv run pytest -q
```
