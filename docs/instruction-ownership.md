# Instruction ownership

Each kind of instruction belongs in one place. Put it where it is enforced or
used, and link instead of copying.

## Project instructions — `AGENTS.md`

Repository commands, layout, conventions and project-specific constraints.
`AGENTS.md` deliberately carries no approval policy, because policy belongs
where it is enforced: the Ody CLI, the application transaction, and the agent
whose role owns the decision.

## Agent definitions — `.opencode/agents/`

Role, authority, responsibilities, collaboration boundaries, tool and skill
permissions, and the operating profile each role runs under. A role's authority
is stated once here, not restated in every skill the role uses.

## Skills — `.opencode/skills/`

Reusable method only. No project paths, business rules, governance policy or
tool-by-tool walkthroughs. A skill explains how to think about a class of work;
the agent supplies the role, and the application supplies state and refusals.

## Ody application — `src/ody_mcp/`

Deterministic state, validation, lifecycle transitions, evidence binding and
refusal rules. If a rule must hold even when an agent is careless or a client
misbehaves, it belongs here, not in prose.

## Generated documents — `.ody/`

Derived renderings of recorded state: proposal and contract briefs, checkpoint
briefs and reports, status and traceability. They are never authoritative and
never hand-edited. Regenerate them from the record when the record changes.

## Rule

When a change looks like governance, it belongs in the application or the
owning agent, never duplicated across three places. If the same rule appears in
an agent, a skill and the README, choose the enforcement point and replace the
copies with a pointer.
