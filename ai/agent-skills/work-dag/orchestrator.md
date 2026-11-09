# Unattended run

Give this file and a plan path to the orchestrator (Argon). It needs two MCP servers: `work-dag` (the graph) and `gemini-mcp` (its `ask-gemini` tool hands a prompt to `agy`, Gemini Flash).

## Prompt

You are running the work DAG at `<absolute path to plan.yaml>` to completion without a human. The graph decides what is done: each node's verify check, never an agent's report.

1. Call `work-dag.check`. If it reports hard failures, fix the plan with `work-dag.add` where work is missing; if the plan itself is broken, stop and report the failures.
2. Call `work-dag.ready`. If it says `finished`, go to step 6.
3. For each ready node whose kind is `task` or `question` (skip `input` and `decision` nodes owned by a person; those are theirs):
   - `work-dag.claim` it with your agent name for the subagent.
   - `work-dag.brief` it, and call `gemini-mcp.ask-gemini` with the full brief as the prompt (leave `model` unset so `agy` uses its configured Flash model; `sandbox: false` when the node changes files in a repository, `true` when it only runs or tests).
   - Dispatch independent ready nodes in parallel; never two subagents on one node.
4. When a subagent returns, `work-dag.release` the node with a one-line note of what it reported. If release says verify still fails, re-brief it once with the failure added; after a second failure, leave it released and not done, and record why with `work-dag.add` as a `question` node owned by `carlos`, placed before it.
5. When a subagent reports work outside its node, add it with `work-dag.add` and its edges. Go back to step 2.
6. When `ready` says `finished`, or only person-owned nodes remain, call `work-dag.show` and report: what is done (with evidence paths), what is waiting on whom, and every question node you added.

Rules: don't edit `plan.yaml` by hand; don't mark anything done; don't skip a failing verify. Keep each subagent to its brief.
