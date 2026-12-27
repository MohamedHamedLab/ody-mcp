# Ody Workflow — From Requirement to Final Delivery

A quick 1-page guide for working with Ody day to day.

## 1. Choose a Risk Lane

| Lane | Best for | Touchpoints |
| --- | --- | --- |
| **Quick** | Bugfix, UI tweak, small refactor | 1 glance at a 5-line plan → say **"go"** → done |
| **Standard** *(default)* | Normal features and milestones | **2 touchpoints:** `/ody/plan` once → `/ody/build` runs everything → merge PR |
| **Strict** *(opt-in)* | Auth, billing, DB migrations, breaking APIs | Explicit owner CLI approvals (`approve-story`, `approve-checkpoint`, `accept-implementation`) |

## 2. New Milestone from a Requirement (Standard Lane)

```text
/ody/start feature billing-alerts: <paste requirement or file path>
```
1. Creates `delivery/billing-alerts/REQUIREMENTS.md` (if needed), updates `FEATURE-MAP.json`, and drafts **1 lean story** (`STORY.md`) with minimal checkpoints.
2. Only asks **real product/design decisions** — not process questions.

```text
/ody/plan feature billing-alerts
```
3. Saves the remaining checkpoint plans in one pass and keeps `FEATURE-MAP.json` updated.

```text
/ody/build feature billing-alerts
```
4. **Build request = approval.** No separate `/ody/approve`, `/ody/review`, or `/ody/accept` pauses:
   - `builder` implements (separate git worktrees for independent checkpoints).
   - `verify_checkpoint` runs your `.ody.toml` checks (`shell=False`), stamps **Built**, **How**, and **Verified commit**, and **auto-syncs the SQLite Knowledge Graph**.
   - `reviewer` silently checks the diff in a fresh context (`builder` fixes any blocking bug before replying).
   - Opens/updates the PR(s) and replies in ~8–10 short lines: **Built**, **How**, **Checks**, **Next**.
5. Try it and **merge the PR**. Done.

## 3. Small Task (Quick Lane)

Skip milestones and stories completely:

```text
Quick lane: fix the empty-state crash on the settings page
```
1. `lead` shares a 5-line diff plan + check command.
2. Reply **"go"**.
3. `builder` implements, runs `verify_checkpoint`, and returns a 6-line summary.

## 4. Resume in a Fresh Chat

```text
/ody/resume
```
Returns a short live snapshot derived from your saved records:
- **Built** — 1 short phrase per completed piece (`Built` + `How`)
- **Stopped at** — exact current checkpoint or open PR
- **Next** — the single command to run next

## 5. Board & Optional Owner Commands

The local board shows compact tabs by default (`Pipeline`, `Feature map`,
`Story graph`) with a `Show all tabs` toggle for `Delivery files` and `Stories`,
live "running checks…" indicators during `verify_checkpoint`, foldable
milestones, zoomable SVG Delivery & Knowledge Graphs with visible `Built`/`How`
node summaries, and selectable `/ody/build <target>` commands on planned cards.

```sh
# Open the local read-only board (uses SQLite WAL mode for smooth concurrency)
uv run ody-mcp board --state /path/to/engineering.sqlite3

# Open the board with session-token-protected Approve / Accept buttons
uv run ody-mcp board --state /path/to/engineering.sqlite3 --enable-actions

# Batch-approve pending Markdown plans interactively
uv run ody-mcp review --batch

# Manually sync delivery/ Markdown into the SQLite Knowledge Graph
uv run ody-mcp sync --state /path/to/engineering.sqlite3 --project /path/to/repo
```
