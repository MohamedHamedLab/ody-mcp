# Ody Agent Coordination Layer

This directory contains reusable OpenCode agents and skills for
Ody-governed engineering work.

## Agents

| Agent | Mode | Responsibility |
| --- | --- | --- |
| `product-orchestrator` | primary | Owner-facing coordination, adaptive delegation, synthesis |
| `product-analyst` | subagent | Product discovery, requirements, outcomes, ambiguity |
| `research-specialist` | subagent | Focused investigation, source assessment, evidence |
| `independent-reviewer` | subagent | Independent challenge of interpretations and proposed work |
| `engineering-lead` | subagent | Native story and checkpoint planning, impact analysis, delivery |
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
| `independent-challenge` | Assumption and design red-teaming |
| `impact-analysis` | Affected engineering knowledge and relationships |
| `story-delivery` | Native stories, checkpoint plans, approval, evidence and acceptance |
| `implementation-engineering` | Authorized, test-driven development |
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
          "--state", "/path/to/engineering.sqlite3",
          "--profile", "full"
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
| Orchestrator, Analyst, Researcher, Reviewer, Architect | Knowledge reads and delivery reads | Denied |
| Engineering Lead | Reads, native story drafting, checkpoint planning | Edits limited to delivery Markdown. Shell limited to `git status`, `git diff --stat` and the checkpoint format check. |
| Implementation Engineer | Knowledge reads, checkpoint and evidence tools | Per-operation confirmation within authorized implementation scope |
| Quality Engineer | Knowledge reads, evidence and review tools | Per-operation confirmation for edits in test paths and for verification commands |

The owner reviews and approves an exact native story revision and each
checkpoint plan interactively:

```bash
uv run ody-mcp approve-story --state "$ody_state" --story "$ody_story_id" --revision "$ody_revision"
uv run ody-mcp approve-checkpoint --state "$ody_state" --checkpoint "$ody_checkpoint_id"
```

After implementation and review, the owner accepts the exact candidate:

```bash
uv run ody-mcp accept-implementation --state "$ody_state" --candidate "$ody_candidate_id" --checkpoint "$ody_checkpoint_id"
```

The Engineering Lead and Implementation Engineer check the saved approval,
scope and freshness before edits. The Quality Engineer returns evidence from
actual checks to the Engineering Lead, including the acceptance criteria
covered and any unresolved failures, and records it against the exact record
revision and Git commit. Other team roles can retrieve the stored evidence.

Use interactive permission prompts and review individual operations with
**Allow once**. OpenCode's `--auto` flag and previously saved **Allow always**
rules can skip prompts. Shell commands and the programs they run inherit the
host account's access. The OpenCode rules block recognizable approval commands
and direct edits to workflow configuration, while same-account shell access
can reach the database or start other processes. Treat approval as cooperative
governance. Stronger isolation requires a host boundary between agent execution
and the owner's approval process and state.

Legacy proposal tools and tables remain only for upgrading older databases and
reading historical approvals. They are not exposed by the MCP server, the CLI,
or the default board.
