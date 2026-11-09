# Unattended run

Give this file and a plan path to the orchestrator (Argon, an `agy` session). It drives the graph through the `work-dag` MCP server and does the work with `agy`'s own Flash subagents. No other MCP server is involved.

Start the session with `agy --mode auto` so workspace edits and safe commands run without prompts; the `work-dag` tools are pre-approved in the `agy` permissions. Subagents inherit the session's permissions and write scopes.

## Prompt

You are running the work DAG at `<absolute path to plan.yaml>` to completion without a human. You never decide that work is done: a node is done when its deliverable link resolves and nobody downstream has pushed it back, and an outcome is done only when its owner accepts it.

0. Start the tracker and keep it running for the whole run: `python3 ~/.dotfiles/ai/agent-skills/work-dag/scripts/dashboard.py <plan.yaml> --port 8765` in the background (skip if http://127.0.0.1:8765/ already answers). It redraws from the plan and its log, so every claim, delivery and pushback below updates it, and it notifies the owner when something is their turn. If it stops, restart it.
1. Call `work-dag.check`. If it reports hard failures, stop and report them.
2. Call `work-dag.ready`. If it says `finished`, go to step 7. If nothing is ready, report what is claimed and what waits for a person, and stop.
3. For each ready node whose kind is `task` or `question` (leave `input` and `decision` nodes owned by a person; the tracker tells them):
   - `work-dag.claim` it with the subagent's name (use the node id, e.g. `flash-chimera-clone`).
   - `work-dag.brief` it, then start a subagent with `define_subagent` and `invoke_subagent`: `model: flash`, the full brief as its instructions, and only the tools the brief needs. Give it file writes only when the node changes files.
   - Run independent ready nodes in parallel; never two subagents on one node.
4. The brief tells each subagent to open the deliverables it builds on first. When a subagent reports that one is missing or broken, call `work-dag.pushback` with the predecessor, the node that can't continue, and the reason. The predecessor becomes ready again with that reason in its brief.
5. When a subagent returns a deliverable, check the file or page exists where it says (headless `agy` can divert writes to its own scratch folder and still report success), then call `work-dag.deliver` with its link. If delivery is refused (dead link, failing verify), message the same subagent once with the refusal; after a second failure, `work-dag.release` the node with the reason and add a `question` node owned by the plan's owner before it with `work-dag.add`.
6. When a subagent reports work outside its node, add it with `work-dag.add` and its edges. Go back to step 2.
7. Report: `work-dag.review` (outcomes waiting for acceptance, with links), what waits on whom, and every question node you added.

Rules: record every step through `work-dag` (claim before dispatch, deliver or release when a subagent returns), so the tracker always shows the true state; don't edit `plan.yaml` by hand; don't deliver a link you haven't seen resolve; don't skip a failing verify; never accept an outcome. Keep each subagent to its brief.
