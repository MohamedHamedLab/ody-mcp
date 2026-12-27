# Ody MCP — Roadmap to the High Standard for Agentic AI Models

A plain-English guide to where Ody MCP stands today, where we are taking it, what changes for people using it, and a clear to-do list to get there.

---

## Where We Are Today

Ody MCP already has a **very strong foundation** for safe, honest AI-assisted software development:

- **Real proof instead of AI promises.** The `verify_checkpoint` tool runs real test commands declared in `.ody.toml` (directly, without a shell), records exact exit codes and output digests, and refuses to stamp a pass if the working tree has uncommitted changes.
- **Clear human ownership.** Drafts, approved plans, verification evidence, and accepted work are kept cleanly separated so AI agents cannot silently approve or accept their own work.
- **Focused session recovery.** `get_engineering_handoff` gives a fresh AI session a compact, bounded summary and explicitly notes anything it left out, rather than dumping huge logs.
- **Simpler recent workflow.** The latest refactor trims 8 agent roles down to 3 (`lead`, `builder`, `reviewer`), organizes work into 3 risk lanes (**Quick**, **Standard**, **Strict**), and aligns all roles on a lean 16-tool `workflow` profile.

**What still holds it back from the high standard for modern AI coding agents:**

- **Missing MCP safety hints.** None of the 40 tools declare *MCP annotations* (short labels telling an AI client whether a tool only reads data, changes files/records, is safe to retry, or reaches outside the project). Without them, clients have to rely on manual per-client allowlists.
- **Heavy tool-definition size.** AI models read tool definitions inside their *context window* (their working memory, measured in *tokens*). Today, `workflow` sends ~77.7 KB (~19,400 tokens) and `full` sends ~245.0 KB (~61,200 tokens) of tool metadata — mostly from auto-generated *output schemas* (detailed descriptions of every field a tool can return).
- **Silent, blocking test runs.** `verify_checkpoint` runs commands synchronously on the main server thread (with timeouts up to 300–3600 seconds) and sends no live progress updates while running.
- **A few rough seams between modes.** `.mcp.json` launches the leaner 12-tool `workflow` profile, while the `builder` and `reviewer` role instructions still assume broader Strict-mode tools that `workflow` does not expose. Some verification edge cases also over-claim pass status or fall back to `"README.md"`.
- **Database locking risk during parallel work.** The SQLite state database does not enable *WAL mode* (Write-Ahead Logging, a SQLite setting that lets readers read smoothly while a writer saves changes). Running the live board alongside parallel agents increases the chance of temporary "database busy" errors.
- **Progress update:** **15 of 17 items** are now complete and checked off below (Priorities 1–3 plus Item 17 packaging & clean-machine trial). Items 15 and 16 remain open pending refreshed client login/network and an owner-selected feature lifecycle.

---

## Where We Will Be

After completing this checklist, Ody MCP will be a **fast, low-friction, cross-client standard** for agentic coding:

- It plugs cleanly into OpenCode, Claude Code, Codex, and other modern MCP clients with minimal setup and clear, automatic read/write permissions.
- It uses far fewer tokens to describe its tools, leaving more of the AI model's working memory for your actual code, requirements, and tests.
- Long test runs stream live progress updates, do not freeze the server, and can be cancelled cleanly.
- Standard (Markdown) and Strict (native SQLite contract) workflows match the tools each agent role expects, with no missing-tool dead ends.
- Watching the live board while multiple agents run in parallel works reliably without locking hiccups or hidden sync failures.
- Verification records stay strictly honest — never claiming more than what was actually checked.
- Error messages tell the AI *exactly what to do next*, so mistakes get fixed in one step instead of guesswork.

---

## How This Affects Users While Using Ody MCP

| Area | Today | After Upgrade |
| --- | --- | --- |
| **Permission prompts** | Repetitive "Allow this tool?" prompts or large manual allowlists because clients cannot tell reads from writes automatically. | Fewer prompts and simpler setup — clients automatically recognize read-only tools and only gate writes or command runs. |
| **Speed & AI quality** | ~19k–61k tokens spent on tool definitions before the AI reads a single line of your code. | Lean tool schemas free up working memory for your codebase, leading to faster responses and better reasoning. |
| **Waiting for tests** | `verify_checkpoint` blocks silently until every check finishes or times out. | Live progress updates show what is running, other read calls stay responsive, and long runs can be cancelled cleanly. |
| **Using Strict mode** | Switching from Standard to Strict under the default `workflow` profile can hit missing tools expected by `builder` or `reviewer`. | Every risk lane exposes the exact tools its agent roles need — no surprise dead ends. |
| **Live board + parallel agents** | Potential "database busy" contention during simultaneous writes and live board polling; board sync errors are silently ignored; unused Strict/legacy tabs clutter the board and graph notes live only on hover. | Smooth concurrent reads and writes with WAL mode, visible sync warnings, cleaner default board tabs, live "running checks…" status, and readable Knowledge Graph nodes with copyable `/ody/build <target>` commands. |
| **Trust in test evidence** | Passing `.ody.toml` checks can mark every acceptance criterion on a contract as passed and fall back to `"README.md"` when paths are empty. | Evidence only records what was truly verified, with no fake fallback path and clear scope labels. |
| **Getting started** | End-to-end verified only in OpenCode; manual local checkout install. | Easy clean-machine install and verified real sessions across multiple AI coding clients. |

### What stays the same

- **Human owners stay in control.** Approvals and final acceptance remain explicit owner decisions; AI agents cannot approve or accept their own work.
- **No breaking changes to your project data.** Existing SQLite state databases and `delivery/` Markdown files keep working as before.
- **Zero-shell safety.** `verify_checkpoint` continues to run configured commands directly without a shell and refuses to stamp dirty working trees.

---

## Everyday Low-Friction Flow (2 Touchpoints — No Endless Approving)

You do **not** have to sit through *plan → review → approve → build → review → accept* for normal work. For everyday features, Ody MCP already uses a **2-touchpoint Standard flow**:

1. **Optional — Pick up where you left off:** Run `/ody/resume`
   - Returns an **8-line snapshot**: what's **Built**, where you **Stopped at**, and the single **Next** command.
2. **Touchpoint 1 — Plan once:** Run `/ody/plan <feature>`
   - `lead` writes **1 lean story** with minimal checkpoints and updates `FEATURE-MAP.json`.
   - It asks **only** real product/design decisions — no ceremony questions, and no separate `/ody/approve` pause.
3. **Touchpoint 2 — Build everything in one shot:** Run `/ody/build <feature>`
   - Requesting `/ody/build` **is** your approval. From here, Ody MCP runs uninterrupted:
     1. **`builder` codes** all eligible checkpoints (using separate git worktrees when checkpoints are independent).
     2. **`verify_checkpoint` runs real tests** from `.ody.toml` (with live progress once Priority 1 is done), stamps the verified commit and short `Built` / `How` summary, and **automatically updates the Board, Feature Map, and SQLite Knowledge Graph**.
     3. **`reviewer` checks silently** in a fresh context against the real diff and test results. If it catches a blocking bug, `builder` fixes it and re-runs `verify_checkpoint` automatically before replying.
     4. **PR is opened or updated** automatically (unless local-only).
   - You get back **8–10 short lines**: **Built**, **How** (+ key files), **Checks** (real pass/fail + PR link), and **Next**.
4. **Done:** Glance at the auto-updated board if you want, and merge the PR when ready.

### Risk lanes at a glance

| Lane | When to use | What *you* actually do |
| --- | --- | --- |
| **Quick** | Bugfix, copy tweak, small refactor | Read a 5-line plan in chat → say **"go"** → get a 6-line verified summary. No story file, no board ceremony. |
| **Standard** *(default)* | Normal features (most work) | `/ody/plan <feature>` → `/ody/build <feature>` → merge PR. Tests, silent review, bug fixes, and Board + Knowledge Graph sync run automatically. |
| **Strict** *(opt-in only)* | Auth, billing, database migrations, breaking APIs | Explicit owner CLI approvals (`ody-mcp approve-story`, `ody-mcp approve-checkpoint`, `ody-mcp accept-implementation`) and mandatory recorded review. |

---

## To-Do List

Work through these in order. **Priority 1** gives the biggest everyday upgrade in AI quality and user comfort.

### Priority 1 — High-Impact Fixes (Fastest Upgrade to Agentic Standard)

- [x] **1. Add MCP `ToolAnnotations` to every tool**
  - **What to do:** Attach `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` labels to all 40 tools, derived from the existing profile definitions so they stay in sync automatically.
  - **Why it matters:** Modern AI clients use these standard hints to auto-allow safe read-only tools and clearly prompt before writes or command execution, removing the need for fragile manual allowlists.
  - **Where in the code:** `src/ody_mcp/profiles.py`, `src/ody_mcp/server.py`, and `src/ody_mcp/server_workflow.py`.
  - **Done when:** Every tool returned by `list_tools()` carries accurate annotations, and a unit test verifies no tool is missing annotations or mislabeled (for example, all `READER_TOOLS` have `readOnlyHint=True`).

- [x] **2. Make `verify_checkpoint` non-blocking with live progress**
  - **What to do:** Run `.ody.toml` check commands asynchronously (without blocking the server loop), emit MCP progress/status updates as each check starts and finishes, and support clean cancellation.
  - **Why it matters:** Users and AI clients stop seeing dead silence during long test suites, read tools stay responsive while tests run, and hung runs can be stopped cleanly.
  - **Where in the code:** `src/ody_mcp/application/check_runner.py` and `src/ody_mcp/server_workflow.py`.
  - **Done when:** Running multiple checks reports step-by-step progress over MCP `Context`, other read calls remain responsive during execution, and cancelling stops the subprocess cleanly.

- [x] **3. Shrink the tool-schema token footprint**
  - **What to do:** Measure and trim oversized auto-generated *output schemas* (for example on `get_engineering_handoff`, `record_checkpoint_review`, and `start_implementation_checkpoint`), and tighten long essay-style tool docstrings (such as `get_implementation_contract`) while keeping essential behavior rules crystal clear.
  - **Why it matters:** Smaller tool schemas leave far more of the AI's context window available for actual code, lowering cost and improving accuracy across every turn.
  - **Where in the code:** `src/ody_mcp/server.py` and `src/ody_mcp/server_workflow.py` (and matching checks in `tests/test_tool_inventory_docs.py` if needed).
  - **Done when:** Serialized tool definitions drop substantially from the current baseline (~77.7 KB / ~19.4k tokens in `workflow`, ~245.0 KB / ~61.2k tokens in `full`) without losing input validation or hurting tool selection.

- [x] **4. Align profiles with agent roles (`workflow` vs. Strict mode)**
  - **What to do:** Decide on one clean mapping between `.mcp.json` (`--profile workflow`), `WORKFLOW_TOOLS`, and the `builder`/`reviewer` role instructions — either add the missing Strict-mode tools (or a compact composite tool) to `workflow`, or clearly separate Standard and Strict profiles. Regenerate harness files afterward.
  - **Why it matters:** Prevents confusing "tool not found" failures when a user or agent steps up from Standard to Strict mode.
  - **Where in the code:** `src/ody_mcp/profiles.py`, `.mcp.json`, `.opencode/agents/builder.md`, `.opencode/agents/reviewer.md`, and `scripts/render_harnesses.py`.
  - **Done when:** Every tool named in `lead`, `builder`, and `reviewer` instructions is present in the profile configured for that role, and `python3 scripts/render_harnesses.py --check` passes.

### Priority 2 — Board & Knowledge Graph Tracking Experience

- [x] **5. Hide unused Strict/legacy tabs by default**
  - **What to do:** Keep the board focused on Standard Markdown delivery views (`Delivery`, `Feature Map`, `Graph`) when a project has no active native contracts or proposals, with a simple toggle link to show all Strict/legacy tabs.
  - **Why it matters:** Keeps everyday tracking clean and uncluttered instead of showing empty governance tabs users do not need.
  - **Where in the code:** `src/ody_mcp/board.py`.
  - **Done when:** Standard-only projects open to a clean, minimal tab bar, Strict projects still show governance tabs automatically, and all tabs remain one click away.

- [x] **6. Show live "running checks…" status on the board**
  - **What to do:** Surface the currently running `verify_checkpoint` command and start time on the active checkpoint card while checks are executing, clearing it automatically when finished.
  - **Why it matters:** Lets users glance at the live board and immediately see what is running right now instead of guessing whether an agent is stuck.
  - **Where in the code:** `src/ody_mcp/application/check_runner.py` and `src/ody_mcp/board.py`.
  - **Done when:** A running verification displays a clear in-progress indicator on the matching card and updates cleanly to pass/fail once done.

- [x] **7. Improve Board & Knowledge Graph formatting**
  - **What to do:** Add cleaner grouping/collapsing by milestone or story, comfortable scroll/zoom handling for larger inline SVG diagrams, and display concise `Built` / `How` text directly inside or beside graph nodes instead of hover-only tooltips.
  - **Why it matters:** Makes progress easy to scan in seconds — even on larger projects — without hovering node by node.
  - **Where in the code:** `src/ody_mcp/board_graph.py` and `src/ody_mcp/board.py`.
  - **Done when:** Larger graphs stay readable without cramped overlaps, milestones/stories can be folded or expanded cleanly, and `Built` / `How` summaries are visible at a glance under the board's zero-external-JS CSP.

- [x] **8. Add a quick copyable `/ody/build <target>` action on planned cards**
  - **What to do:** Show a compact, easy-to-copy `/ody/build <target>` command box (keeping within the board's strict `default-src 'none'` CSP — no external scripts) on every planned/ready checkpoint card.
  - **Why it matters:** Cuts jumping from the board back to your AI chat down to one second.
  - **Where in the code:** `src/ody_mcp/board.py`.
  - **Done when:** Planned and ready cards show the exact `/ody/build <target>` command ready to select/copy, and board tests confirm CSP safety stays intact.

### Priority 3 — Reliability, Data Integrity & Agent Ergonomics

- [x] **9. Enable SQLite WAL mode for smooth concurrency**
  - **What to do:** Enable `PRAGMA journal_mode = WAL` and `PRAGMA synchronous = NORMAL` on writable SQLite connections (leaving read-only connections unchanged).
  - **Why it matters:** Allows the live local board and parallel agents to read and write smoothly at the same time with far fewer temporary lock errors.
  - **Where in the code:** `src/ody_mcp/store.py`.
  - **Done when:** Writable databases open in WAL mode cleanly, read-only connections still work against them, and existing store/migration tests pass.

- [x] **10. Stop silently swallowing board sync errors**
  - **What to do:** Replace the silent `except Exception: pass` after a board Approve/Accept action with explicit error logging and a clear visible notice on the board page.
  - **Why it matters:** If syncing Markdown updates into the SQLite graph ever fails, the owner sees it right away instead of assuming the board and database agree.
  - **Where in the code:** `src/ody_mcp/board_actions.py`.
  - **Done when:** A simulated sync failure surfaces a clear notice to the user while still recording the valid Markdown decision, and a test covers that path.

- [x] **11. Fix verification evidence edge cases in `verify_checkpoint`**
  - **What to do:** Remove the hardcoded `("README.md",)` fallback when changed/allowed paths are empty, and stop marking *every* acceptance criterion on every `Behavior` as passed unless the check explicitly maps to those criteria (or clearly record it as suite-level evidence instead).
  - **Why it matters:** Keeps Ody MCP's core promise — honest, trustworthy evidence — completely airtight.
  - **Where in the code:** `src/ody_mcp/application/check_runner.py`.
  - **Done when:** Empty path lists never invent `"README.md"`, and tests verify that unmapped suite checks do not silently over-claim per-criterion passes.

- [x] **12. Add actionable recovery hints to error responses**
  - **What to do:** Add a short, optional next-step hint to common public failures (such as `CONTRACT_STALE`, `SCHEMA_UPGRADE_REQUIRED`, and dirty-working-tree refusals) telling the agent or owner the exact tool or CLI command to resolve the issue.
  - **Why it matters:** Agents self-correct in one turn instead of retrying blindly or asking unnecessary questions.
  - **Where in the code:** `src/ody_mcp/errors.py` and `src/ody_mcp/error_mapping.py`.
  - **Done when:** Key failure codes return consistent, plain-English next-step hints covered by unit tests.

- [x] **13. Expose read-only views as MCP Resources (and key flows as Prompts)**
  - **What to do:** Expose common read-only snapshots (project summary, active handoff, delivery progress) as *MCP Resources* (browseable read-only data links like `ody://summary`), and optionally expose core workflows (plan, resume, review) as *MCP Prompts* (reusable starter instructions).
  - **Why it matters:** Improves native discoverability and usability across MCP clients that surface resources and prompts directly in their UI.
  - **Where in the code:** `src/ody_mcp/server.py` (or a small dedicated module registered during `build_server`).
  - **Done when:** Clients can list and read the core `ody://` resources without calling write tools, and tests verify read-only safety.

- [x] **14. Clean up stale docstrings and roadmap text**
  - **What to do:** Update the outdated note in `register_implementation_candidate` saying candidate verification/review is "not implemented yet", and update the "next three things" section of `docs/roadmap-status.md` so it matches the fact that Phase 5's trusted runner is already delivered.
  - **Why it matters:** Keeps agents and human contributors from trusting contradictory status notes.
  - **Where in the code:** `src/ody_mcp/server.py` and `docs/roadmap-status.md`.
  - **Done when:** Tool docstrings and roadmap docs tell the same accurate story, and documentation tests pass.

### Priority 4 — Cross-Client Proof & Distribution

> **Note:** Item 17 is verified locally (wheel/sdist build, isolated `uvx` clean-machine trial, CI build smoke test, and install/upgrade docs); tagging `v0.1.0` and publishing to a registry remain for the owner. Items 15 and 16 remain unchecked pending external client login/network and an owner-selected feature lifecycle.

- [ ] **15. Verify a second MCP client end-to-end**
  - **Observed status (2026-12-27):** Blocked on external client auth/network — Claude Code `2.1.283` returned `OAuth session expired and could not be refreshed`; Codex `0.177.4` hit `Connection refused` to the Responses API and stalled reconnecting. Ready to re-run once client login/network is available.
  - **What to do:** Run a real end-to-end session in Claude Code or Codex (not just static config tests) covering server startup, tool discovery, permission prompts, `verify_checkpoint`, and session handoff.
  - **Why it matters:** Proves portability across real AI coding tools and catches subtle client differences early.
  - **Where in the code:** Document results in `docs/harnesses.md` and `docs/roadmap-status.md`.
  - **Done when:** A second client completes a real workflow and its verified support status is updated with actual observations.

- [ ] **16. Run one real end-to-end feature lifecycle**
  - **What to do:** Take one real, owner-selected feature from initial plan through implementation, `verify_checkpoint`, fresh-context review, and owner acceptance.
  - **Why it matters:** Validates that the entire loop feels fast, clear, and reliable on real work — not just sample fixtures.
  - **Where in the code:** Record outcomes and any friction points in `docs/roadmap-status.md`.
  - **Done when:** The feature finishes cleanly through the full loop with accurate board, Markdown, and SQLite records.

- [x] **17. Publish clean-machine installation & release packaging**
  - **Observed status (2026-12-27):** Verified locally — PEP 639-clean `pyproject.toml`, warning-free `uv build` (`ody_mcp-0.1.0-py3-none-any.whl` 278 KB + `.tar.gz` 237 KB), CI build/smoke steps in `.github/workflows/ci.yml`, isolated `uvx` clean-wheel trial (CLI `init`/`status`/`sync`/`handoff` + full 16/16 annotated stdio MCP handshake + 3 resources + 4 prompts + `verify_checkpoint` with `graph_synced=True`), and install/upgrade/backup docs in `README.md` and `docs/migrating-a-project.md`. Tagging `v0.1.0` and publishing to a registry are left to the owner.
  - **What to do:** Tag a versioned release, verify clean-machine install (for example via `uv tool install` or `uvx`), and document simple backup and upgrade steps.
  - **Why it matters:** Lets new users adopt Ody MCP in minutes without cloning and wiring up a local development checkout.
  - **Where in the code:** `pyproject.toml`, `README.md`, and `docs/migrating-a-project.md`.
  - **Done when:** A fresh machine can install, run `ody-mcp init`, and serve tools with zero manual patches.

---

## How to Track Progress

- **Finish Priority 1 (items 1–4)** to reach the high standard for everyday agentic use: safer automatic permissions, dramatically leaner context usage, live non-blocking test runs, and consistent role/profile alignment.
- **Finish Priority 2 (items 5–8)** to make the Board and Knowledge Graph cleaner, easier to scan, live during test runs, and one-second actionable from any planned card.
- **Finish Priority 3 (items 9–14)** to harden reliability for parallel agents, live board usage, honest evidence, and one-step error recovery.
- **Finish Priority 4 (items 15–17)** to prove cross-client support and make Ody MCP easy for anyone to install and trust.
