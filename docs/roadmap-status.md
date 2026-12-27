# Roadmap status

## Where this stands

Phases 1–9 are complete (including Phase 5's trusted check runner via `.ody.toml`
and `verify_checkpoint`). Phases 10–12 remain partially open:

- **Phase 5 — trusted check runner (delivered).** `verify_checkpoint` executes
  project-declared checks from `.ody.toml` with `shell=False`, records real exit
  codes and SHA-256 output digests, runs scope checks, and updates Markdown
  `## Result` fields atomically (refusing to stamp dirty working trees).
  Caller-supplied `record_implementation_evidence` remains available for
  manual observations.
- **Phase 10 — client portability and confirmed MCP discovery.** OpenCode is the
  only verified end-to-end client. A second client needs real registration,
  discovery and permission sessions, not another document.
- **Phase 11 — a real end-to-end lifecycle.** This requires a real
  owner-selected feature to travel from proposal through acceptance; a framework
  exercise cannot establish it.
- **Phase 12 — distribution and packaging (in progress).** MIT `LICENSE`,
  GitHub Actions CI (`.github/workflows/ci.yml` with `uv build` and `uvx` wheel
  smoke check), warning-free wheel/sdist build (`ody_mcp-0.1.0`), clean-machine
  `uvx` CLI + 16-tool stdio MCP trial, and install/upgrade/backup docs
  (`README.md`, `docs/migrating-a-project.md`) are complete. Tagging `v0.1.0`
  and publishing to a package registry remain open for the owner.

## What is built

Phase 1 established the principles: the owner authorizes, a proposal is not a
record, and evidence is not approval. The application keeps those distinctions
in its transactions and the owner CLI rather than only in prose.

Phase 2 consolidated delivery around three roles (`lead`, `builder`,
`reviewer`) with Quick/Standard/Strict risk lanes, explicit permission
boundaries, and single-hop delegation.

Phase 3 made the instructions reusable and shared: canonical agent and skill
definitions, instruction-ownership rules, generated-document pointers and drift
tests that fail when a definition references an unknown tool, skill or profile.

Phase 4 delivered the reusable methods: discovery, requirements, domain
modelling, behaviour specification, architecture evaluation and explanation,
research, evidence assessment, proposal authoring, implementation, verification,
impact analysis, independent challenge and code review.

Phase 5 delivered the trusted check runner (`.ody.toml` + `verify_checkpoint`)
so Ody runs declared checks directly and stores real exit codes and output
digests.

Phase 6 built the MCP foundation: a local stdio server with 40 tools, six
launch profiles (including the lean 16-tool `workflow` profile), schema 22,
read-only operation and a handoff bundle for a fresh session.

Phase 7 built engineering knowledge: revisioned requirements, stories,
behaviours and decisions; temporal relationships; impact analysis; traceability;
story graphs; recorded provenance; and search.

Phase 8 built change governance: versioned proposals and revisions, staleness
scoped to touched records and constraining decisions, validation, withdrawal
and digest-bound owner approval that applies atomically.

Phase 9 built implementation governance and assurance: contract revisions,
owner authorization and revocation, path scope checks, checkpoint plans with
generated briefs and reports, immutable candidates, reviews and findings,
acceptance readiness, and owner acceptance with drift reporting.

## Known limits

- `verify_checkpoint` runs declared `.ody.toml` checks directly; manual
  `record_implementation_evidence` still stores caller-reported observations.
- Identities are unauthenticated local input. Approver and reviewer names are
  cooperative attribution, not an authentication boundary.
- Profiles limit which tools a server exposes. They do not stop the same OS
  account from editing files or opening the database directly.
- There is no full historical graph replay for data written before schema 9.
  Historical reads are supported only where the recorded data allows them.
- OpenCode is the verified client. Other clients have discovery evidence at
  most; end-to-end roles, permissions and handoff are not proven.
- Local wheel/sdist packaging and an isolated `uvx` clean-wheel trial (CLI +
  16-tool stdio MCP handshake + `verify_checkpoint`) are verified; tagging a
  release and publishing to a package registry remain open.

## The next three things, in order

1. Confirm MCP discovery, annotations, progress updates, and role behavior in a
   second client (Claude Code or Codex), including enforced permissions.
2. Run one real end-to-end feature lifecycle from plan through `verify_checkpoint`,
   review, and owner acceptance.
3. Package and distribute: versioned release, clean-machine install (`uv tool install`
   / `uvx`), backup and upgrade guide, and companion agents/skills.

## How to resume

Open a session in this repository and run the read-only handoff against the
project database:

```bash
uv run ody-mcp handoff --state <project-database>
```

Then read `docs/tool-inventory.md` for the tool surface and this file for state,
limits and the next work. Do not rely on a previous conversation. If the handoff
reports a stale contract, an active blocker or a pending decision, resolve that
before starting new engineering work.
