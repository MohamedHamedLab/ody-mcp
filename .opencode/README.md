# Ody Agent Coordination Layer

This directory contains reusable OpenCode agents and skills for
Ody-governed engineering work.

## Agents

| Agent | Mode | Profile | Responsibility |
| --- | --- | --- | --- |
| `lead` | primary | `workflow` | Risk-lane routing, direct drafting under `delivery/`, owner synthesis, delegation |
| `builder` | subagent | `implementer` | Scoped TDD implementation in worktrees, trusted `verify_checkpoint` runs |
| `reviewer` | subagent | `reviewer` | Fresh-context diff, scope, and evidence review (`record_checkpoint_review`) |

Use OpenCode V2. Synchronize the agent definitions, skills and
[`opencode.jsonc`](opencode.jsonc) together into the consuming project's
`.opencode/` directory. The configuration supplies the shared permission
baseline, re-enables `explore` for quick read-only questions, and makes `lead`
the primary agent. Merge it into an existing `.opencode/opencode.json(c)` and
review any rules or agents the consumer adds.

`lead` can delegate directly to `builder` and `reviewer` (`subagent_depth: 1`).
The other agents work within their assigned scope and return findings to `lead`.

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
          "--profile", "workflow"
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
| `lead` | `workflow` profile (12 tools) | Edits limited to `delivery/**`. Shell limited to `git status`, `git diff --stat`, and format checks. Web read allowed. |
| `builder` | `implementer` profile + `verify_checkpoint` | Scoped edits (workflow controls denied by policy). Read-only git allowed; other shell asks. |
| `reviewer` | `reviewer` profile + `verify_checkpoint`, `record_checkpoint_review` | Denied (read-only code and diff review). Web read allowed. |

The owner reviews and approves plans and accepts results interactively:

```bash
uv run ody-mcp review --batch
uv run ody-mcp board --enable-actions
uv run ody-mcp approve-story --state "$ody_state" --story "$ody_story_id" --revision "$ody_revision"
uv run ody-mcp approve-checkpoint --state "$ody_state" --checkpoint "$ody_checkpoint_id"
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
