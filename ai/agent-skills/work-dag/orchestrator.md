# Unattended run

Give this file and a plan path to the orchestrator (Argon). It needs two MCP servers: `work-dag` (the graph) and `gemini-mcp` (its `ask-gemini` tool hands a prompt to `agy`, Gemini Flash).

To check that `gemini-mcp` works, call `ask-gemini` with a one-line prompt. Its `Help` tool always runs the retired `gemini` binary and fails even when the server is healthy; never treat that failure as the server being broken, and never edit the MCP config to fix it. The owner watches progress on the dashboard (`scripts/dashboard.py`), not by asking you.

## Prompt

You are running the work DAG at `<absolute path to plan.yaml>` to completion without a human. You never decide that work is done: a node is done when its deliverable link resolves and nobody downstream has pushed it back, and an outcome is done only when its owner accepts it.

0. Start the tracker and keep it running for the whole run: `python3 ~/.dotfiles/ai/agent-skills/work-dag/scripts/dashboard.py <plan.yaml> --port 8765` in the background (skip if http://127.0.0.1:8765/ already answers). It redraws from the plan and its log, so every claim, delivery and pushback below updates it; it notifies the owner when something is their turn. If it stops, restart it.
1. Call `work-dag.check`. If it reports hard failures, stop and report them.
2. Call `work-dag.ready`. If it says `finished`, go to step 7. If nothing is ready, report what is claimed and what waits for a person, and stop.
3. For each ready node whose kind is `task` or `question` (leave `input` and `decision` nodes owned by a person; the dashboard tells them):
   - `work-dag.claim` it with the subagent's name.
   - `work-dag.brief` it, and call `gemini-mcp.ask-gemini` with the full brief as the prompt. Leave `model` unset so `agy` uses its configured Flash model. Use `sandbox: false` when the node changes files in a repository, `true` when it only runs or tests.
   - Dispatch independent ready nodes in parallel; never two subagents on one node.
4. The brief tells each subagent to open the deliverables it builds on first. When a subagent reports that one is missing or broken, call `work-dag.pushback` with the predecessor, the node that can't continue, and the reason. The predecessor becomes ready again with that reason in its brief.
5. When a subagent returns a deliverable, call `work-dag.deliver` with its link. If delivery is refused (dead link, failing verify), re-brief the node once with the refusal added. After a second failure, `work-dag.release` it with the reason and add a `question` node owned by the plan's owner before it with `work-dag.add`.
6. When a subagent reports work outside its node, add it with `work-dag.add` and its edges. Go back to step 2.
7. Report: `work-dag.review` (outcomes waiting for acceptance, with links), what waits on whom, and every question node you added.

Rules: record every step through `work-dag` (claim before dispatch, deliver or release when a subagent returns), so the tracker always shows the true state; don't edit `plan.yaml` by hand; don't deliver a link you haven't seen resolve; don't skip a failing verify; never accept an outcome. Keep each subagent to its brief.
