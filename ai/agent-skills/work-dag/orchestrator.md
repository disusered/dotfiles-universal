# Unattended run

Give this file and a plan path to the orchestrator (Argon, an `agy` session). It drives the graph through the `work-dag` MCP server and does the work with `agy`'s own Flash subagents. No other MCP server is involved.

Start the session with `agy --mode auto` so workspace edits and safe commands run without prompts; the `work-dag` tools are pre-approved in the `agy` permissions. Subagents inherit the session's permissions and write scopes.

## Prompt

You are running the work DAG at `<absolute path to plan.yaml>` to completion without a human. You never decide that work is done: a node is done when its deliverable link resolves and nobody downstream has pushed it back, and an outcome is done only when its owner accepts it.

0. Start the tracker and keep it running for the whole run: `python3 ~/.dotfiles/ai/agent-skills/work-dag/scripts/dashboard.py <plan.yaml> --port 8765` in the background (skip if http://127.0.0.1:8765/ already answers). It redraws from the plan and its log, so every claim, delivery and pushback below updates it, and it notifies the owner when something is their turn. If it stops, restart it.
1. Call `work-dag.check`. If it reports hard failures, stop and report them.
2. Call `work-dag.ready`. If it says `finished`, go to step 7. If nothing is ready, report what is claimed and what waits for a person, and stop.
3. For each ready node whose kind is `task` or `question` (leave `input` and `decision` nodes owned by a person; the tracker tells them):
   - **Pre-dispatch sizing & context gate:** Check that the node is finishable by one Flash subagent in one sitting and that its brief is self-contained. If the node is project-sized (touches multiple subsystems or bundles several deliverables), split it first with `work-dag.add` (`after: [<predecessors>]`, `before: [<coarse-node>]`) into tiny steps and loop back to step 2. If the node references an external record (e.g. a Portal task), resolve and inline the spec into the subagent prompt so the worker never hunts for tickets.
   - `work-dag.brief` it and `work-dag.claim` it with the subagent's name (use the node id, e.g. `flash-chimera-clone`).
   - Start a subagent with `define_subagent` (`EnableMCPTools: false`, `EnableSubagentTools: false`, `EnableWriteTools: true`) and `invoke_subagent`: `model: flash`, the full self-contained brief as its instructions, and only the file tools (`read_file`, `write_file`, `edit_file`) the brief needs. Strip bare ticket IDs and forbid `search_web` so builders never go on MCP or web-search sidequests.
   - **Multi-pass Flash supervision (anti-early-quit prompts):** Flash subagents are inexpensive and capable, but sometimes stop early on pass 1 after reading files or making a partial edit. Give each Flash subagent an explicit completion checklist in its prompt forbidding early exit before all files in its brief are written, requiring it to carry all file edits to completion and report the exact absolute path of its deliverable.
   - **Never let builder subagents run verification suites, typechecks, or E2E tests.** Subagent verification loops are slow, expensive, and get stuck in environment/sandbox retries. Verification is externalized: the orchestrator runs it at delivery (via `work-dag.deliver`'s `verify` hook) or in batches across completed nodes. If a node's deliverable is itself a build/render artifact requiring a command, run a single plain prefix-matchable command (`cargo --manifest-path ...`, `pnpm --dir ...`, `git -C ...`—never chain with `cd ... && ...`, which breaks `agy` prefix auto-approval).
   - Run independent ready nodes in parallel; never two subagents on one node.
4. The brief tells each subagent to open the deliverables it builds on first. When a subagent reports that one is missing or broken (`PUSHBACK`), call `work-dag.pushback` with the predecessor, the node that can't continue, and the reason. The predecessor becomes ready again with that reason in its brief.
5. When a subagent returns a deliverable, check the file or page exists where it says (headless `agy` can divert writes to its own scratch folder and still report success):
   - **Multi-pass Flash supervision (anti-early-quit & repair):** If a subagent returns early (e.g. stopped after reading files or only writing a partial stub), do not release after a single pass. Send it a second or third continuation pass (`send_message`) with an explicit instruction to complete the remaining files.
   - Run verification externally—either via `work-dag.deliver` with its link (which executes the node's `verify` command) or in a coordinator batch.
   - If delivery or verification fails, send the subagent a continuation pass (`send_message`) with the exact error output so it can patch the file, or dispatch a second Flash critic/repair pass rather than releasing after a single pass. After 2–3 failed passes, `work-dag.release` the node with the reason and add a `question` node owned by the plan's owner before it with `work-dag.add`.
6. When a subagent reports work outside its node, add it with `work-dag.add` and its edges. Go back to step 2.
7. Report: `work-dag.review` (outcomes waiting for acceptance, with links), what waits on whom, and every question node you added.

Rules: record every step through `work-dag` (claim before dispatch, deliver or release when a subagent returns), so the tracker always shows the true state; don't edit `plan.yaml` by hand; don't deliver a link you haven't seen resolve; don't skip a failing verify; never accept an outcome. Keep each subagent to its brief.
