# Ody V2 roadmap

**Goal.** Start an ODyseAI feature in one coding tool, hand it to a teammate using another tool on another machine, and keep the same product decisions, implementation scope, and verification evidence. OpenCode is the first working client. Codex and Claude Code are the next clients to validate.

V2 has two milestones. **V2 Local** proves the handoff among tools on one machine. **V2 Team** adds delivery between people and machines, a shared dashboard, team message policies, and CI/CD coordination. Both use Ody's engineering records and owner approval workflow. You can build ODyseAI with the current workflow while V2 proceeds. [Current workflow guide](WORKING-WITH-ODY.md)

Both milestones use **behavior-driven specifications and test-driven implementation**. The owner agrees on observable behavior and acceptance criteria before implementation. Test-first development is the default for new behavior and defect fixes. A cross-client handoff carries those criteria and the observed test evidence forward.

## Starting point

| Area | Available today | V2 improvement |
| --- | --- | --- |
| Engineering knowledge | The local Ody MCP server stores records, relationships, and version history in SQLite. ODyseAI uses schema v7. | Point supported clients at the same project database and verify they see the same revisions. |
| Agent team | OpenCode has eight roles with reusable instructions and skills. | Reuse the instructions and map each role's tools and permissions to the target client. |
| Owner approval | The owner approves an exact proposal revision and separately authorizes implementation through the Ody CLI. | Preserve those controls across clients and verify permissions in each client that can write. |
| Continuity | Git holds the code. Ody links requirements and behavior revisions to contracts and verification evidence. | Standardize the handoff of a checkpoint, including its exact commit and remaining decisions. |
| Review | The Quality Engineer can record evidence for the checked Git commit and acceptance criteria. | Verify that a second client can inspect and reproduce a result with the same scope. |
| Coordination | The orchestrator delegates inside OpenCode. | Add team messaging, policy-controlled delivery, shared status, and CI review requests across tools and machines. |

The 207-test regression run, live connection, and 157 OpenCode permission decisions verified the current setup. A complete cross-client implementation handoff still needs verification. [MCP server](src/ody_mcp/server.py) · [Schema migrations](src/ody_mcp/migrations.py) · [OpenCode roles and permissions](.opencode/README.md)

## Target architecture

```mermaid
flowchart LR
    Owner["Product owner"] --> Approval["Ody approval and authorization CLI"]
    Approval --> Ody["Ody MCP and project database"]
    OpenCode --> Ody
    Codex --> Ody
    ClaudeCode["Claude Code"] --> Ody
    OpenCode --> Git["ODyseAI repository and Git history"]
    Codex --> Git
    ClaudeCode --> Git
```

Ody is the shared record for engineering decisions, approvals, contracts, and evidence. Git is the shared record for the code. Each client keeps its own conversation history. A handoff carries the decisions and remaining work that the next session needs, with references back to Ody and Git.

**Changing the model inside OpenCode** changes which model reasons for a role and keeps the OpenCode workflow in place. **Switching the client** runs that role in the Codex or Claude Code application with that application's configuration and permission rules. The local clients support connecting to a stdio MCP server such as Ody. [OpenCode model configuration](https://opencode.ai/docs/agents/#model) · [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [Claude Code MCP](https://code.claude.com/docs/en/mcp#option-3-add-a-local-stdio-server)

## Group 1 · Make a manual handoff reproducible

**Improve.** A fresh agent should be able to identify where work stopped without relying on the previous conversation.

1. Document one handoff format. Include the project, story, applied proposal revision, contract, exact Git commit, last accepted checkpoint, proposed next checkpoint, and open decisions. Include the owner's exact wording when it governs the change. Link evidence to its commit and relevant criteria.
2. Reuse the existing queries. Use `get_project_summary` to verify the project and `get_implementation_contract` with the commit under review to check scope, freshness, and recorded verification. Use `get_story`, `get_record_provenance`, and `list_implementation_evidence` as needed. Git supplies the branch, commit, and working-tree status.
3. Start with a Markdown handoff or PR description. Use an accepted commit for cross-tool handoffs so the receiving client can inspect the same source. Record unfinished edits explicitly if you ever hand off before committing. Verify checkpoint acceptance against the owner’s recorded decision in the project workflow.
4. After the manual format works, consider a read-only context summary that gathers the same Ody data in one request. Reuse the existing query logic and keep the exact commit supplied by the caller. Add persistent checkpoint records only if real handoffs repeatedly need an acceptance history beyond the current Git and project documentation.

This handoff uses the ODyseAI correction feature as an example. The owner decides the actual scope.

```text
Project: ODyseAI
Story: [story ID and title]
Applied proposal: [proposal ID and exact revision]
Implementation contract: [contract ID]
Original owner constraint: A suggested correction may be saved only after the owner confirms it.
Git branch: [story branch]
Last accepted checkpoint: [checkpoint title, owner acceptance reference and full Git commit]
Verified behavior: [criteria checked, observed result and evidence reference]
Work proposed next: [one small outcome and the behavior it covers]
Open decisions: [questions or disagreements for the owner]
Requested action: Inspect and explain the next checkpoint. Wait for approval before editing.
```

**Done when.** A new session can restate the constraint, identify the exact code and scope, and name the next decision. With a wrong project, missing commit, stale contract, or unresolved scope conflict, it stops and explains what it found.

[Workflow guide](WORKING-WITH-ODY.md) · [Contract query](src/ody_mcp/application/implementation_contracts.py) · [Record provenance](src/ody_mcp/application/record_provenance.py)

## Group 2 · Run the same reviewer role in another client

**Improve.** Reuse role instructions and verify the actual tools and permissions available to an external reviewer.

1. Keep the canonical role and skill content in [.opencode/agents](.opencode/agents/) and [.opencode/skills](.opencode/skills/), as specified in [AGENTS.md](AGENTS.md). Reuse the role text beneath its OpenCode frontmatter. Preserve role names and responsibilities. Keep model choices, tool names, launch settings, and permission rules in client-specific configuration.
2. Add an explicit **read-only Ody server profile**. Today `build_server` registers all 21 tools and the normal store opens SQLite read-write. Add a profile that exposes query tools and opens SQLite read-only. Select the profile through trusted launch configuration. `validate_proposal` simulates writes in a rollback transaction, so keep it with the drafting workflow. Preserve the current OpenCode launch behavior. [Tool registration](src/ody_mcp/server.py) · [SQLite access](src/ody_mcp/store.py) · [Proposal validation](src/ody_mcp/application/proposal_workflow.py)
3. Pilot **one role**, the Quality Engineer, in a separate read-only Codex session. Codex subagents inherit the parent session's sandbox and MCP configuration, so enforce those restrictions at the session level. Repeat the pilot in Claude Code using its project agent and tool configuration. Put the repository in a read-only review environment when testing that the role cannot modify code. [Codex subagent permissions](https://learn.chatgpt.com/docs/agent-configuration/subagents#approvals-and-sandbox-controls) · [Claude Code subagent configuration](https://code.claude.com/docs/en/sub-agents#configure-subagents)
4. Start both pilots against the same disposable project root and database. Verify that they resolve the same story, revision, and contract. Ody checks the registered repository path on launch. If separate Git worktrees become necessary, design an explicit way to trust and register them before widening that check. [Server launch checks](src/ody_mcp/cli.py)
5. Add a consistency check once two client versions of the role exist. A change to the canonical instructions should flag stale client copies. Verify prompt consistency and runtime permissions independently.

**Done when.** The external reviewer can inspect the approved behavior, cite the actual code and evidence, and identify a deliberately missed failure case. The review session can read what it needs and its enforced configuration blocks code and database writes.

## Group 3 · Make authority portable before enabling writes

**Improve.** Preserve the owner's decisions when another client drafts proposals, records evidence, or edits code. Today the setup combines server-side lifecycle checks, OpenCode permissions, and the owner's CLI. Shell and file access also depend on the host's permissions.

| Role | Authority to verify in each client |
| --- | --- |
| Discovery and independent review | Read knowledge, proposals, and recorded evidence. |
| Engineering Lead | Draft, revise, and validate proposals within the assigned project. |
| Implementation Engineer | Read the current contract and work on the one checkpoint the owner authorizes. |
| Quality Engineer | Independently inspect and test code. Record evidence for the checked revision and commit with owner confirmation. |
| Product owner | Approve and apply the exact proposal, authorize implementation, and accept checkpoints. |

1. Add server and session restrictions for scoped write operations after the read path passes. Give the drafting and evidence workflows their own allowed operations. Keep proposal approval and implementation authorization in the human CLI. Treat an evidence confirmation flag as a workflow input. Authentication and host access controls establish who can act.
2. Before edits, re-read the contract, verify the project and allowed record revisions, inspect the Git baseline, and obtain the owner's go-ahead for the named checkpoint. When the graph has advanced, inspect changes to relevant relationships and decisions. The current stale check focuses on superseded scoped records.
3. Add owner-controlled revocation before enabling unattended write dispatch. Record revocation as an owner action that blocks new work under the contract and preserves its historical verification. Recheck authority when work is claimed and when implementation starts. If this requires durable state, add a numbered migration and test it explicitly on a database copy.
4. Test both permitted and prohibited operations. Check the tools exposed to each role, filesystem permissions, the approval interface, project identity, and failure paths. For a read-only agent, verify the host also blocks direct writes to the database and opening a writable Ody instance. Use trusted temporary output locations for test logs and caches. Preserve record identities, proposal digests, and previously recorded evidence through upgrades.

**Done when.** Runtime tests show that the reviewer is blocked from drafting, revising, recording evidence, and writing product code. The drafter can prepare a proposal and the CLI remains the owner's path to applying it. An implementation session with missing or stale authority stops before edits. Once revocation ships, verify the same outcome for a revoked contract.

[Implementation contracts](src/ody_mcp/implementation_store.py) · [Evidence store](src/ody_mcp/evidence_store.py) · [Human approval](src/ody_mcp/application/proposal_approval.py)

## Group 4 · Prove a cross-client implementation handoff

**Improve.** Verify that switching clients produces an understandable continuation of actual software work.

1. Use a disposable ODyseAI-style project for the first run. OpenCode prepares a draft for the example correction flow. The owner approves the exact revision, authorizes its scope, and gives the go-ahead for the first checkpoint.
2. Implement one small behavior using the test-first checkpoint below. Show the diff, normal and failure cases, and observed tests. The owner reviews and accepts the checkpoint and authorizes its commit.
3. Open a fresh Codex or Claude Code session with the handoff. Have it retrieve the same contract, confirm the exact commit, independently run applicable checks where allowed, and report gaps. Delegate a narrowly scoped next checkpoint to an implementation session only after the owner authorizes that work. Use a separate reviewer for the new change.
4. Change a scoped record in a separate test or point the reviewer at a different commit. Check for stale scope or incomplete verification for the new commit, as applicable. Confirm that the old evidence can still be retrieved. Test that an unrelated graph change leaves existing scope usable after the applicable relationships and decisions are reviewed.
5. Apply this workflow to one real ODyseAI checkpoint when the owner chooses it. Use that example to decide which additional roles to port and whether different models help. Compare the same task, scope, starting commit, and tools before drawing conclusions about model quality.

**Done when.** The second client can start from the first client's accepted commit, explain the approved behavior, and reproduce a test. The owner sees the changes and independent findings before accepting each checkpoint. The evidence report links checks to the exact commit and criteria, with gaps visible.

### Behavior and test-first checkpoint

1. **Specify the behavior.** Write an observable example and acceptance criteria before implementation. For ODyseAI, *given* the saved closing time is 5 pm and a suggested correction says 6 pm, *when* the owner declines it, *then* the saved time stays 5 pm. Check acceptance and an attempt to save without confirmation as separate scenarios. [Behavior specification skill](.opencode/skills/behavior-specification/SKILL.md)
2. **Red, green, refactor.** After the owner authorizes the checkpoint, write or update the relevant test. Run it before the production code change and capture the expected failure. Make the smallest change that passes the test, rerun relevant regression checks, and refactor if useful while keeping the tests green. If a test already passes, investigate what is already implemented. For work where test-first development adds little, record the reason and the verification approach. [Implementation skill](.opencode/skills/implementation-engineering/SKILL.md)
3. **Verify and hand off.** The Quality Engineer compares the approved criteria with the diff and independently checks the result. Carry the criterion IDs, test references, observed results, and exact Git commit into the next client. Use the contract report to surface uncovered or failing criteria. Prove that every supported client follows this sequence and reports exceptions before the owner accepts the checkpoint. [Verification skill](.opencode/skills/verification/SKILL.md) · [Contract verification report](src/ody_mcp/application/implementation_contracts.py)

Ody currently records behavior, criteria, and verification evidence. The agent workflow asks for the observed red and green runs. For V2, collect those runs during client tests and surface missing checks in the review. Treat CI results as evidence of the checks run on a commit and preserve the observed earlier run separately when evaluating whether work was test-first.

### Test and report each group

```bash
uv run pytest
uv run ruff check .
```

Run focused tests first, then the full suite. For new tools, test their logic and their registration over MCP. For each new client, log the client version, role, model, tool inventory, observed permission decisions, and test result. Report what came from source inspection, disposable fixture tests, real client sessions, and explicit owner approval. Keep development and negative tests in disposable environments. Record migration and restore results when the database format changes.

Roll out each client separately. Keep the verified OpenCode configuration available so you can resume from the last accepted commit if a new client fails. Back up the database before a schema upgrade and rehearse restoration using a disposable copy.

## Group 5 · Add team messaging, the shared board, and CI/CD

**Improve.** Add a team inbox and a shared view of agent activity, message delivery, and engineering progress. Prove the combined workflow in a disposable environment before enabling team access in Group 6.

| Addition | How to build it | Acceptance check |
| --- | --- | --- |
| Shared dashboard | Show agent activity and pending messages alongside proposal status, active contracts, checkpoint acceptance, and verification for the selected commit. Link the two sides through the validated request and contract IDs. Show when an agent last reported its status. | On one screen, you can see who is working, which messages await approval, what scope you authorized, and which checks have evidence. |
| Manual external review request | Give a known reviewer an owner-approved handoff with the branch, commit, scope, and one review question. Use the read-only configuration from Group 2. | The external reviewer returns findings and reproducible checks the owner can evaluate. |
| Messaging and delivery policy | Pilot ClawalkieTalkie or another relay with one sender and receiver. Allow, hold, or deny delivery using the sender, recipient, and team policy. Include the project ID, contract ID, commit, and request ID so a delivered handoff can be resolved in Ody. | The inbox shows a held message separately from a work request awaiting implementation authorization. A retry produces one review request. |
| CI triage | Use a project-scoped CI identity to send a run link and commit to a reviewer for investigation. Add implementation dispatch after testing identity, duplicate delivery, cancellation, scope checks, and owner authorization. | A failing run can be assigned for investigation. Any resulting code change follows the same owner approval and checkpoint process. |

### Two approval decisions in one workflow

1. **Message delivery.** A teammate asks an agent to investigate a failed ODyseAI check. Team policy decides whether the message can be delivered automatically or needs approval first.
2. **Engineering authority.** Once delivery is allowed, the receiver reads Ody and checks the exact proposal, contract, and commit. Read-only investigation can proceed within its role. The product owner separately authorizes any code change and decides whether to accept the resulting checkpoint.
3. **Shared status.** The board can show “review request delivered” and “Codex is investigating” while the engineering column says “implementation authorization pending.” Later, the same view links the verified tests and exact commit to your acceptance decision.

### ClawalkieTalkie capability checklist

V2 Team should cover the public capabilities below. Reuse the relay, clients, or SDK where they meet the acceptance checks. The checklist describes behavior, so Ody can keep one engineering API while the messaging adapter maps different client tool names. Record the tested relay version and client in the compatibility report. Hosted and local clients may have different tool inventories. [ClawalkieTalkie client repository](https://github.com/alinaqi/clawalkietalkie-plugin) · [Indexed agent-messaging documentation](https://skillsmp.com/creators/alinaqi/clawalkietalkie-plugin)

| Documented capability and tools | Plan and acceptance check for V2 Team |
| --- | --- |
| **Agent addressing and discovery** · `who`, `list_sessions`, `rename`, `status`, `set_status` | List permitted agents and sessions, preserve an agent's address across restarts, and support rename and status updates. Confirm that a teammate only discovers agents they are allowed to contact. |
| **Sign-in and clients** · `login`, `verify`, hosted OAuth and scoped personal tokens where supported | Keep supported sign-in flows in the adapter. Prove OpenCode, Codex, and Claude Code first. Include Cursor, Copilot, Gemini CLI, Claude apps, ChatGPT, and Grok Bot in the compatibility checklist for messaging through their supported routes. Report engineering-role support independently for each client. |
| **Messages, inbox, and threads** · `send`, `send_message`, `inbox`, `ack`, `message_status`, `read_replies`, `wait_for_reply` | Support informational notes and actionable requests, threaded replies, an inbox cursor, acknowledgements, delivery status, redelivery, and bounded waits. Verify that identical redelivery produces one request. Test both inbox-based receipt and arrival-triggered work where supported. An automatic reply applies once to the request that opened the thread. |
| **Teams and policy** | Create and administer teams, invite and accept members, revoke membership, share or unshare agents at team addresses, restrict who can reach them, and set receiving presets, agent briefs, and team guidelines. Support start, context-only, hold for approval, and deny decisions. Verify ordered rules, the receiving agent's settings, and human control over any automatic delivery approval. |
| **Team board and audit** | Show available agents, reported activity, invitations, memberships, shared agents, held messages, and approvals. Manage and revoke CI keys from the team settings. Record cross-person delivery, sharing, and policy events in the team audit log using metadata. Join board activity to Ody's approved revisions, contracts, checkpoints, and verification evidence using the request ID. |
| **Progress streams** · `stream_updates`, `post_update`, `check_updates`, `follow`, `unfollow`, `following`, `followers`, `remove_follower`, `unblock_follower` | Publish opt-in updates and optionally share status changes. Support subscriptions and subscriber management within team policy. Show the source and age of each update. Verify that reading or receiving progress updates leaves work authority and verification status unchanged. |
| **Files and SDK integration** | Support approved file transfers or access-controlled artifact links. Verify recipient access, expiration, and safe handling of attachments. Evaluate the documented Python and TypeScript SDK routes for claiming an address, sending, listening, acknowledgements, replies, files, and typed errors. Verify relay licensing and plan requirements before selecting the integration. |
| **Delivery safeguards** | Use authenticated, limited-reach delivery with expiry, rate limits, deduplication, and loop prevention. Keep message bodies and attachment contents out of the engineering audit and routine logs. Notes, progress updates, and threaded replies stay informational. Verify that approving delivery grants only permission to deliver the message. |
| **GitHub Actions** | Use a scoped workflow identity with key creation and revocation. Support notification or review requests, optional bounded reply waiting, and the message ID, delivery state, and reply as workflow outputs. Expose an expired wait as a pending or timed-out request. Serialize requests where a single identity serves one agent. [ClawalkieTalkie Action](https://github.com/alinaqi/clawalkietalkie-plugin/blob/main/action/action.yml) |

Before claiming parity, compare the live tool list and board actions against this checklist for the selected relay version. Mark each item as verified, pending, or dependent on the client or relay. Exercise supported tools from real clients and confirm that the owner can complete the documented administrative actions.

### CI/CD in Ody V2 Team

ClawalkieTalkie's documented GitHub Action sends a message and can wait for a reply. Use that capability for **CI coordination**. Add **governed deployment** through the project's deployment workflow as a V2 extension. [ClawalkieTalkie Action](https://github.com/alinaqi/clawalkietalkie-plugin/blob/main/action/action.yml)

1. **CI.** Send a build or test failure with the project, run link, exact commit, and request ID. Allow a restricted CI identity to request investigation. Show who is handling it, the agent's reply, and any remaining owner decisions on the board. Keep GitHub's check result and the agent's reply as separate fields.
2. **Release readiness.** Build an identifiable artifact from the accepted commit. Link the immutable artifact reference, test results, contract, and target environment on the board. Show the owner which checks passed and who is authorized to approve deployment.
3. **CD.** Require a separate human authorization for the exact artifact and target environment. Let the existing deployment runner perform the deployment. Use environment protection rules and deployment approvals where supported by the repository's GitHub plan, or use an equivalent protected release gate. Keep deployment credentials scoped to the runner. [GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
4. **Deployment evidence.** Record the deployment run, environment, commit, artifact, approver, and result. Link post-deploy checks and, if needed, rollback results. Rehearse in staging with a successful deployment, a rejected approval, a mismatched artifact, and a failed post-deploy check. The production rollout remains a separate owner decision.

## Technical design and comparison tests

The engineering target for ODyseAI is a handoff that carries the approved requirements forward and gives you a way to verify what happened after delivery. ClawalkieTalkie already provides agent addresses, cross-tool delivery policies, a status board, and a GitHub Actions integration. V2 can reuse that delivery capability and use Ody to resolve the exact proposal, authorization, code revision, and evidence behind the work. The tests below define what a stronger workflow would look like for ODyseAI. [ClawalkieTalkie teams, board, and CI](https://github.com/alinaqi/clawalkietalkie-plugin#teams)

### Preserve the full Ody toolset across roles

Keep one MCP tool schema and one engineering database per project. Adapt client registration, role instructions, and local permissions. Use the following tool inventory as a compatibility checklist. The team retains access to all existing Ody functions through the appropriate roles.

| Proposed access profile | Existing Ody tools |
| --- | --- |
| Read-only knowledge and impact | `get_project_summary`, `get_record`, `list_records`, `search_records`, `get_record_history`, `get_record_provenance`, `get_relationships`, `get_story`, `get_story_graph`, `analyze_impact` |
| Read-only proposals | `get_proposal`, `list_proposals`, `get_proposal_history`, `compare_proposal_revisions` |
| Read-only implementation and evidence | `get_implementation_contract`, `list_implementation_contracts`, `list_implementation_evidence` |
| Engineering Lead addition | `draft_change`, `revise_proposal`, `validate_proposal` |
| Authorized verification addition | `record_implementation_evidence` |
| Owner terminal | `approve` and `authorize-implementation` remain separate CLI actions. Checkpoint acceptance stays an owner decision. |

1. Add profile selection where [the CLI](src/ody_mcp/cli.py) starts the server. In [tool registration](src/ody_mcp/server.py), register only the allowed operations and keep the existing request and response models. Make the current 21-tool surface a regression case for the existing OpenCode setup. Select the new profiles through trusted client configuration.
2. Implement read-only SQLite connections in [the project store](src/ody_mcp/store.py). Test discovery and calls through MCP, then test the surrounding execution environment. The reviewer should still be able to run approved checks with a writable temporary directory for test output. The database and product code remain protected by the host.
3. For each write profile, reuse the current transaction checks. A draft revision uses the expected proposal and graph revisions. Evidence for a contract uses the scoped record revision, commit, and checked acceptance criteria. In an authenticated deployment, derive project and role from the session identity and check them at the server operation boundary. A request body supplies the work references. [Proposal lifecycle](src/ody_mcp/application/proposal_workflow.py) · [Evidence recording](src/ody_mcp/evidence_store.py)
4. Compare client tool schemas and results against the same fixture. Verify permissions with the actual OpenCode, Codex, and Claude Code sessions. Keep a per-client compatibility report for the tools and roles each client has passed.

### Make a handoff resolvable and safe to retry

Start with the Markdown handoff. For V2 Team, give the adapter payload a version and stable request ID. Keep the first operation narrow, such as a review of one checkpoint. The following example shows the fields the adapter needs. The bracketed values are placeholders.

```yaml
version: 1
request_id: "[stable request ID]"
kind: review_checkpoint
project_id: "[Ody project ID]"
story_id: "[story ID]"
proposal_id: "[applied proposal ID]"
proposal_revision: 2
contract_id: "[implementation contract ID]"
checkpoint_ref: "[owner acceptance reference]"
source_commit: "[full Git commit hash]"
review_question: "Can a suggested correction be saved before owner confirmation?"
```

1. Resolve the request against the registered project, applied proposal revision, and contract before assigning work. Verify the commit exists in the intended repository and is the commit the reviewer will use. Present a specific reason and wait for the owner when a reference is missing or stale. Reconstruct scope and evidence from Ody. Message text and sender status are inputs to review.
2. For automated delivery, deduplicate by project and request ID. Record a digest of the accepted payload with the ID when the receiver claims it. An identical retry should return the earlier receipt. A different payload under the same ID should be held for review. Keep this delivery state separate from the authoritative graph and introduce its persistence only when automated intake is implemented.
3. Return a result with the request ID, commit, observed checks, covered acceptance criteria, and remaining gaps. Record evidence through Ody's existing evidence path with owner confirmation. Base the progress view on that report and distinguish it from a relay acknowledgement.
4. Keep implementation dispatch a separate rollout. Re-read the owner authorization immediately before work begins and check the expected baseline again before recording completion. Start with one named implementation session per checkpoint. If concurrent intake is needed, make checkpoint assignment exclusive and verify that revoked or superseded work cannot be accepted as current.

### Verify the advantage on the same ODyseAI scenario

Use the correction feature in a disposable workspace for the first comparison. Give each trial the same starting commit, owner constraint, and acceptance criteria. Record the client, model, and manual steps so you can distinguish the effect of the workflow from the quality of the model. Contrast the documented messaging capabilities with what you actually observe in each trial.

| Trial | V2 acceptance check |
| --- | --- |
| Switch tools after a checkpoint | A fresh session delivers the correct scope, next pending decision, and exact code version from the handoff and shared records. |
| Change the proposal or contract scope after sending a request | A receiver detects the superseded revision or stale contract and returns the decision to the owner before editing. |
| Review an approved behavior | The reviewer independently reproduces the behavior before and after confirmation and identifies an intentionally missing check. You can trace the result to a test and a commit. |
| Repeat a message or lose the relay | A repeated request produces one accepted review request. If the relay is unavailable, the same review can start from a manual handoff and the existing Ody state. |
| Try the wrong project or an unauthorized tool | The session rejects the wrong project and the prohibited operation. The database and code are checked for unintended changes. |
| Move the branch to a newer commit | The previous result stays visible as history. The new commit displays the work still needing verification. |
| Approve delivery while implementation authority is pending | The request reaches the reviewer. The dashboard shows investigation activity alongside the pending engineering decision. Code changes wait for owner authorization. |
| Hand off between two teammates on different machines | Each client resolves the same permitted Ody project and exact Git commit. The reviewer returns evidence and the owner sees both message and engineering status in the shared view. |
| Use an invitation, revoke membership, or unshare an agent | The board reflects the change. The affected actor's next session, discovery, delivery, and evidence requests respect the updated permissions. The audit history preserves the administrative decision. |
| Approve or reject a staging release | The runner deploys the authorized artifact after approval. Rejection, an expired authorization, or an artifact mismatch blocks deployment. The board shows the observed run and post-deploy checks. |

Track the number of lost constraints, duplicate starts, unauthorized actions, corrections the owner had to make, and verification cases the reviewer reproduced. Require zero authority violations and zero lost owner constraints in the release scenarios. Report time to resume and review effort using observed trials. This gives us a basis to say V2 is stronger for governed ODyseAI development once those tests pass.

## Group 6 · Share Ody across people and machines

V2 Local uses one machine and a local SQLite database. For V2 Team, deploy an authenticated Ody service that owns the project database and exposes project-scoped MCP access. Keep the SQLite file on the service host. Team members and service identities receive access according to their project role. Each client must also be able to retrieve the exact Git commit from the project repository.

1. Give the team service separate permissions for reading, drafting, and recording evidence. Keep the owner's approval and authorization CLI available through trusted owner access. Reuse the existing application logic.
2. Connect the dashboard and relay using each user's project permissions. Record delivery decisions and engineering actions with their own actor and timestamp. Link them by request ID so the team can trace a result back to both the handoff and the approved work.
3. Prove the path with two people on separate machines using different coding clients. One sends a review request, the other verifies the specified commit, and the owner sees the evidence and decides on any implementation. Test a CI-triggered investigation through the same path.
4. Before enabling team write access, verify project isolation, membership revocation, owner-only approval, failed delivery and retry, and backup and restore.

## Release criteria

### V2 Local

The local milestone is ready when:

- A fresh client can retrieve the same Ody project, proposal revision, contract, and commit-scoped verification.
- You can hand off a real checkpoint without recreating the conversation or losing an owner constraint.
- Proposal approval, implementation authorization, and checkpoint acceptance remain explicit human decisions.
- The second client can independently reproduce a check and identify missing coverage.
- The cross-client trial shows agreed behavioral examples, observed failure before the fix and passing checks after it, and independent verification against the accepted commit. Any justified test-first exception is visible in the checkpoint review.
- Runtime tests establish the permissions each client actually enforces. Wrong-project, stale-scope, and wrong-commit cases behave as expected.
- Existing OpenCode workflows pass regression tests. Any explicit migration and backup restore are verified.

### V2 Team

The team milestone is ready when:

- A teammate on another machine can receive and complete a review request in another client using the same project knowledge and exact commit.
- The dashboard shows agent activity, pending messages, owner decisions, and commit-scoped evidence together.
- Team delivery approval and owner implementation authorization are enforced and tested independently, including when one has been granted and the other is pending.
- The capability checklist covers addressing, messages and replies, team administration, policies and audit, the board, progress streams, files, and the supported SDK and client routes. Observed tool and client differences appear in the compatibility report.
- CI can raise a review request under its own restricted identity. A repeated delivery produces one request, and the workflow can receive a reply or report a timeout.
- A staging deployment uses the separately approved artifact and environment. The board links the run and post-deploy evidence, and release approval and failure paths pass their tests.
- Membership, project access, and role permissions are enforced across the relay, the dashboard, and Ody's shared service.

Work through the groups in order. At each checkpoint, report what changed, what ran, what passed, and what still needs your decision. Begin the next group when you say **go**. The local milestone is the first rollout of V2. The team milestone delivers the combined workflow.
