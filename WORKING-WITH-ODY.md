# Working with Ody

You describe what you want in OpenCode. The Product Orchestrator helps you understand the idea, brings in specialists when useful, and returns decisions to you. Ody MCP stores the agreed requirements, their approval history, and evidence from implementation. Git records the actual code changes.

The usual path is **idea → clarify → review a proposal → approve it → authorize implementation → build and review one chunk at a time → verify the result**. You can stop at any step to ask questions, change direction, or decide that the work is unnecessary.

## 1. Start with the idea

In any project set up with Ody, start a fresh OpenCode session in that project and use `product-orchestrator`. For the existing ODyseAI setup:

```bash
cd "$HOME/workspace/odyseai"
opencode
```

Try a prompt like this. The correction feature is an example you can replace with your own idea.

> I want business owners using ODyseAI to review a suggested correction to what the assistant understands about their business. The assistant may suggest a correction, and it must wait for the owner to confirm before saving it. Quote this constraint in any handoff. Inspect the existing code and relevant project knowledge. Help me understand the idea, challenge your interpretation, and show me the decisions I need to make. Keep this read-only for now.

**What to expect.** The orchestrator may answer directly or ask the Product Analyst to clarify who uses the feature and what should happen. It may ask the Research Specialist for evidence or the Independent Reviewer to challenge assumptions. For instance, a reviewer could point out that your request says approval is required to save a correction, while background monitoring and automatic suggestions are still open decisions.

You should see your original wording, what the agents found, what they inferred, and a short list of questions whose answers would change the design. Existing code tells you what the product does today. Owner decisions establish what you want it to do.

## 2. Agree on observable behavior

When you're ready to decide, say what should happen in ordinary language. For the example:

> I’ve decided that the owner can accept or decline a suggested correction. Accepting saves the selected correction. Declining leaves the existing business information in place. Have the Engineering Lead prepare and validate a draft proposal. Show the behavior and acceptance criteria in plain language, mark remaining questions, and stop for my review.

The Engineering Lead checks existing records and dependencies, then drafts the relevant stories, requirements, behaviors, and acceptance criteria. Ody can compare revisions if you change your mind during review. Ask to see the smallest concrete example that would let you judge each rule.

For example, if ODyseAI has recorded **closes at 5 pm** and suggests **closes at 6 pm**, the acceptance test should show **5 pm** before confirmation and **6 pm** after acceptance. A separate test starts at **5 pm**, declines the suggestion, and checks that **5 pm** is still saved. Both you and the engineer can tell whether each case passes.

Proposal validation checks whether the engineering records and relationships can be applied. The Independent Reviewer and you assess whether the proposed behavior matches your intention.

## 3. Ask for a walkthrough whenever the stack is unfamiliar

Yes, the current model can help explain the stack. The orchestrator can bring in the Software Architect for deeper questions. Ask the agent to explain the current project first and show where its explanation comes from.

> Pause the plan and keep this read-only. Walk me through what happens in ODyseAI when a business owner clicks **Accept**, using one concrete example. Show where the screen sends the request, where the rule is checked, where the information is saved, and where a test would prove it. Point to the actual files you inspected. Tell me which parts already exist and which would be added. Keep the current stack and bring any proposed change to me with the reason and trade-offs.

You can ask for a smaller example, a diagram, or a side-by-side explanation of the current and proposed behavior. If an answer is uncertain, ask the agent to show the relevant code or run a focused check with your permission. Wait to approve until you can explain the important behavior back in your own words. Switching technologies is a design decision you make when the existing approach has a concrete limitation.

## 4. Approve the proposal and authorize code separately

1. **Approve the engineering knowledge.** Ask the Lead for the exact proposal ID, revision, and approval command. You run the command and review its preview. Confirm when the scope matches what you agreed to. Ody applies that revision to the engineering knowledge graph.
2. **Authorize implementation.** Ask the Lead to propose the first chunk and show which approved requirements and behaviors it needs. Once you understand that scope, run the separate authorization command. You can select a subset by repeating `--record` for the IDs the Lead gives you. Pass the resulting contract ID back to the orchestrator.

The ODyseAI commands have this shape. Replace the placeholders with the exact values shown by the Lead. This example authorizes one record for the first chunk.

```bash
ody_state="$HOME/.local/share/ody/projects/odyseai/engineering.sqlite3"
ody_proposal_id="PASTE-PROPOSAL-ID"
ody_revision="PASTE-REVISION-NUMBER"
ody_record_id="PASTE-RECORD-ID-FOR-THIS-CHUNK"

uv run --directory "$HOME/workspace/ody-mcp" ody-mcp approve \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision"

uv run --directory "$HOME/workspace/ody-mcp" ody-mcp authorize-implementation \
  --state "$ody_state" --proposal "$ody_proposal_id" --revision "$ody_revision" \
  --record "$ody_record_id"
```

Run each command yourself in an interactive terminal when you reach that decision. The contract pins the approved record revisions. If a scoped record changes, the contract becomes stale and the Lead returns to you to review the updated scope.

## 5. Build and accept one chunk at a time

A chunk is a piece of observable behavior you can understand, test, and review in one sitting. Use your existing story branch and checkpoint workflow in ODyseAI. A correction feature might start with the rule that a suggestion cannot save information, followed by the owner’s accept and decline flow. The actual split should come from inspecting the repository and its tests.

**Before the chunk**, ask for the behavior, the expected changes, the test the engineer will run, and any decision you need to make. Use this prompt:

> Plan only the first checkpoint under contract [ID]. Describe the outcome in one sentence, walk me through a normal case and a failure case, and show the files you expect to change and the checks you intend to run. Wait for me to authorize this checkpoint. Once I authorize it, implement and test only that checkpoint. Show me the diff, the observed test results, and the independent review. Wait for my authorization before creating a candidate commit. Have the exact commit independently reviewed before I decide on acceptance.

For a recorded checkpoint, the Lead gives you its plan and exact
`ody-mcp approve-checkpoint` command. Run it in your terminal before starting.
If you want a smaller or different plan, run `ody-mcp withdraw-checkpoint`
with the checkpoint ID and reason, then have the Lead propose a replacement.
Several checkpoints can use the same current contract. On schema v21 each
proposal records the Git baseline for its own candidate comparison.

**During the chunk**, the Implementation Engineer follows the approved behavior through the existing code, adds or updates the relevant test, and makes the smallest suitable change. For a new behavior or defect, ask to see the test fail for the expected reason before the fix and pass after it. Use **Allow once** for proposed shell and edit operations you understand. Keep OpenCode in interactive mode so those prompts are available.

**After the chunk**, ask for a walkthrough of the diff. Authorize the exact
candidate commit when you are ready for independent review. The engineer
registers that commit, attaches it to the checkpoint, and has the Quality
Engineer verify that exact candidate. When readiness is clear, run the
owner's `ody-mcp accept-implementation` command with the candidate and
checkpoint IDs. If a finding changes product behavior, scope, or
architecture, review the implications before continuing.

## 6. Ask for evidence you can check

The Independent Reviewer challenges the interpretation before implementation. The Quality Engineer independently inspects the code and runs checks afterwards. Ask the Quality Engineer to start with the approved criteria and actual diff so the review has its own basis.

> For each acceptance criterion, show me the behavior you checked, the test or manual steps, the actual result, and a file or output I can inspect. Verify the approved path and a failure case. Tell me which checks used a test double and which ran the real integration. List gaps and disagreements before recommending acceptance. Show the evidence for the exact candidate commit before I decide whether to accept it.

You should be able to answer three questions from the review:

1. Which requirement or behavior does this change satisfy?
2. What observed result proves it, and can I reproduce that result?
3. Which conditions remain unverified, and do any of them affect my decision?

A passing test supports the cases it actually exercises. A separate reviewer may use the same underlying model, so ask them to gather their own evidence and explain any disagreement. If a required check fails or lacks evidence, keep the checkpoint open.

A contract verification report shows uncovered acceptance criteria for the selected commit, and the story graph shows linked requirements, behaviors, and recorded progress. If the reviewed code changes, ask for fresh evidence on the new commit. If the approved behavior changes, review the proposal and the contract again. The final decision to accept, merge, or deploy stays with you.

## Pick up where you left off

In a later session, ask Ody to retrieve the current knowledge and confirm the exact checkpoint before continuing:

> Find the current story, the approved proposal and implementation contract, the last checkpoint I accepted, and the verification evidence for its commit. Tell me what is verified, what is still open, and the smallest next checkpoint. Wait for my decision before editing.

Ody's approvals and OpenCode prompts govern the workflow. The host system controls filesystem access. Keep each authorization narrow and use the tests, diff, and independent review to make your acceptance decision.
