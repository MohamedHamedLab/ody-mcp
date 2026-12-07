# Ody Agent Coordination Layer

This directory contains reusable OpenCode agents and skills for
Ody-governed engineering work.

## Agents

| Agent | Mode | Responsibility |
| --- | --- | --- |
| `product-orchestrator` | primary | Owner-facing coordination, adaptive delegation, synthesis |
| `product-analyst` | subagent | Product discovery, requirements, outcomes, ambiguity |
| `research-specialist` | subagent | Focused investigation, source assessment, evidence |
| `independent-reviewer` | subagent | Independent challenge of interpretations and proposals |
| `engineering-lead` | subagent | Engineering formalization, impact analysis, proposals, delivery |
| `software-architect` | subagent | Technical design, alternatives, trade-offs |
| `implementation-engineer` | subagent | Authorized implementation and test-driven development |
| `quality-engineer` | subagent | Independent verification and evidence assessment |

Use OpenCode V2. Synchronize the agent definitions, skills and
[`opencode.jsonc`](opencode.jsonc) together into the consuming project's
`.opencode/` directory. The configuration supplies the shared permission
baseline and makes `product-orchestrator` the primary agent. Merge it into
an existing `.opencode/opencode.json(c)` and review any rules or agents the
consumer adds.

The orchestrator can delegate to the Product Analyst, Research Specialist,
Independent Reviewer and Engineering Lead. The Engineering Lead can delegate
to the Software Architect, Implementation Engineer and Quality Engineer.
OpenCode's `experimental.subagent_depth` setting allows these two levels.
The other agents work within their assigned scope and return findings to
their caller.

## Skills

| Skill | Primary use |
| --- | --- |
| `product-discovery` | Customer problems, opportunities, alternatives |
| `requirements-analysis` | Requirements, rules, stories, scope |
| `domain-modelling` | Business vocabulary, relationships, lifecycle rules |
| `behavior-specification` | Observable behavior and acceptance criteria |
| `architecture-evaluation` | Architectural alternatives and trade-offs |
| `architecture-explanation` | Explaining existing systems and concepts |
| `research-methodology` | Focused investigation and comparison of alternatives |
| `evidence-assessment` | Source quality, sufficiency and uncertainty |
| `independent-challenge` | Assumption and proposal red-teaming |
| `impact-analysis` | Affected engineering knowledge and relationships |
| `engineering-proposals` | Ody proposal drafting, revision and validation |
| `implementation-engineering` | Authorized, test-driven implementation |
| `verification` | Tests, regression checks and verification evidence |
| `code-review` | Diff review against criteria and scope, severity and blocking |

Agents own responsibilities. Skills provide reusable methodology.

## Ody MCP registration

The agents expect the Ody MCP server to be registered as `ody`, because tool
permissions use the resulting `ody_<tool>` action names.

Add the server to the consuming project's OpenCode configuration:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "ody": {
        "type": "local",
        "codemode": false,
        "command": [
          "uv", "run", "--directory", "/path/to/ody-mcp",
          "ody-mcp", "serve",
          "--project", "/path/to/project",
          "--state", "/path/to/engineering.sqlite3"
        ]
      }
    }
  }
}
```

Use a database initialized for the consuming project and keep it outside the
agent's worktree. Use a separate database and workspace for experiments.
`codemode: false` exposes each Ody tool directly under its `ody_<tool>` name.
The shared permission baseline also denies OpenCode's generic Code Mode
`execute` action and leaves tools from other MCP servers denied by default.

## Authority boundaries

| Role | Ody access | File editing and shell |
| --- | --- | --- |
| Orchestrator, Analyst, Researcher, Reviewer, Architect | Knowledge reads, proposal reads and validation | Denied |
| Engineering Lead | Reads, validation, draft and revision | Edits limited to proposal JSON under `.ody/proposals/`. Shell denied. |
| Implementation Engineer | Knowledge reads, proposal reads and validation | Per-operation confirmation within authorized implementation scope |
| Quality Engineer | Knowledge reads, proposal reads and validation | Per-operation confirmation for edits in test paths and for verification commands |

The owner approves and applies an exact proposal revision interactively with
`uv run ody-mcp approve ...`. The owner then authorizes implementation of the
selected scope with `uv run ody-mcp authorize-implementation ...`. The Engineering
Lead and Implementation Engineer check the saved contract and its freshness
before edits. Proposal implementation contracts require schema v7.
The Quality Engineer returns evidence from actual checks to the Engineering
Lead, including the acceptance criteria covered and any unresolved failures.
On schema v6 or later, it can request confirmation to record those observations
in Ody. For contract work, it records the contract ID and checked acceptance
criteria, then retrieves verification for the checked commit. Other team roles
can retrieve the stored evidence.

Use interactive permission prompts and review individual operations with
**Allow once**. OpenCode's `--auto` flag and previously saved **Allow always**
rules can skip prompts. Shell commands and the programs they run inherit the
host account's access. The OpenCode rules block recognizable approval commands
and direct edits to workflow configuration, while same-account shell access
can reach the database or start other processes. Treat approval as cooperative
governance. Stronger isolation requires a host boundary between agent execution
and the owner's approval process and state.

For nested proposal payloads, the Engineering Lead can use `operations_file`
on the existing draft and revision tools. Ody reads the JSON from the project's
`.ody/proposals/` directory and validates it before storing an immutable
revision. Inline JSON arrays continue to work.
