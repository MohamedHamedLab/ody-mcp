# Roadmap status

## Where this stands

Phases 1–4, 6, 7, 8 and 9 are complete. Phase 5 and Phases 10–12 are
deliberately deferred:

- **Phase 5 — check identity and a trusted runner.** Ody records observations,
  not executions. Turning a check into a stable identity and running it with
  trustworthy provenance changes the evidence contract and needs a runner
  boundary decision.
- **Phase 10 — client portability and confirmed MCP discovery.** OpenCode is the
  only verified end-to-end client. A second client needs real registration,
  discovery and permission sessions, not another document.
- **Phase 11 — a real end-to-end lifecycle.** This requires a real
  owner-selected feature to travel from proposal through acceptance; a framework
  exercise cannot establish it.
- **Phase 12 — distribution and packaging.** Interfaces and schemas are still
  settling. Release/version discipline, a licence decision, CI and a
  clean-machine install test are not yet in place.

## What is built

Phase 1 established the principles: the owner authorizes, a proposal is not a
record, and evidence is not approval. The application keeps those distinctions
in its transactions and the owner CLI rather than only in prose.

Phase 2 built the eight-role team: orchestrator, product analyst, research
specialist, independent reviewer, engineering lead, software architect,
implementation engineer and quality engineer, each with an operating profile,
permission boundary and delegation path.

Phase 3 made the instructions reusable and shared: canonical agent and skill
definitions, instruction-ownership rules, generated-document pointers and drift
tests that fail when a definition references an unknown tool, skill or profile.

Phase 4 delivered the reusable methods: discovery, requirements, domain
modelling, behaviour specification, architecture evaluation and explanation,
research, evidence assessment, proposal authoring, implementation, verification,
impact analysis, independent challenge and code review.

Phase 6 built the MCP foundation: a local stdio server with 42 tools, five
launch profiles, schema 21, read-only operation and a handoff bundle for a fresh
session.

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

- Evidence is recorded, not executed. Ody stores what a caller reports; it does
  not run tests, builds or scans.
- Identities are unauthenticated local input. Approver and reviewer names are
  cooperative attribution, not an authentication boundary.
- Profiles limit which tools a server exposes. They do not stop the same OS
  account from editing files or opening the database directly.
- There is no full historical graph replay for data written before schema 9.
  Historical reads are supported only where the recorded data allows them.
- OpenCode is the verified client. Other clients have discovery evidence at
  most; end-to-end roles, permissions and handoff are not proven.
- There is no packaging or release process: no published distribution,
  companion asset packaging, CI release pipeline or clean-machine installation
  trial.

## The next three things, in order

1. Phase 5: define check identity and a trusted runner, separating observed
   execution from caller assertion.
2. Confirm MCP discovery and role behaviour in a second client, including the
   permissions that client actually enforces.
3. Package and distribute: versioned release, licence, CI, clean-machine
   install, backup and upgrade, and the companion agents and skills.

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
