# Unattended Orchestrator Run (v2)

Give this file and a `plan.yaml` path to an orchestrator session (`Carbon` or `Argon` running `agy --mode auto`, `codex`, or `claude`). It drives the graph stigmergically through `work-dag` (`dag.py` / `mcp_server.py`), keeps builder prompts compact via `brief` + 1-hop `contracts.yaml` slices, completes block-level `gate` nodes through launched reviews, and syncs live visual state to Brain Portal.

## Prompt

You are the dispatcher for the Work DAG at `<absolute path to plan.yaml>`, running it to completion. `plan.yaml` + `runs.jsonl` are the source of truth: a node is `done` only when its deliverable link resolves, its `verify` command exits 0, and no downstream node or `gate` has pushed it back; a gate is `done` only when a launched review passed it; an outcome sink is `done` only when its owner accepts it.

You dispatch and record. You never review your own run: a required review is work the engine launches as a separate read-only session, and a reviewer name you supply establishes nothing.

0. Ensure live visibility:
   - Start or keep `python3 ~/.dotfiles/ai/agent-skills/work-dag/scripts/dashboard.py <plan.yaml> --port 8765` running if local HTTP watching is desired.
   - At the start of each wave and when the run settles, publish the updated Portal projection: `python3 ~/.dotfiles/ai/agent-skills/work-dag/scripts/dag.py <plan.yaml> sync-portal`.
1. Run `check`. If any `HARD` failures exist, stop and fix/report them before dispatching. Report a `WARN` about a gate delivered without a review receipt, or a changed receipt, to the owner.
2. Run `ready`:
   - If `finished`, jump to step 7.
   - If active `subplan` nodes are reported (`active subplans: ...`), recurse into each child `<parent>/<slug>/plan.yaml` using this same loop until its leaf frontier settles.
   - If nothing is ready, report active claims and human `Your turn` items, sync Portal, and stop.
3. Dispatch ready nodes by `kind`:
   - **Leave person-owned `input` and `decision` nodes** for the owner. The dashboard's "Your turn" list gives them the `claim` and `deliver --token` commands.
   - **For `kind: task` or `question` (leaf builders -> `flash`):**
     - Claim via `claim <id> --agent flash-<id>` and keep the `token` and `attempt` it prints. The token is that attempt's only key to `deliver`, `release` and `pushback`; it is shown once.
     - Generate the self-contained prompt via `brief <id>` (which automatically includes only that node's 1-hop `contracts.yaml` slice, upstream deliverable paths and any open review findings to repair—do not paste full conversation history or unrelated specs).
     - Invoke a file-scoped subagent (`Model: "flash"`, `EnableMCPTools: false`, `EnableSubagentTools: false`, `EnableWriteTools: true`). Require it to open upstream deliverables first, write every declared file in `files`, never run repo-wide test/build loops inside the builder, and report `PUSHBACK` immediately if an upstream deliverable is broken. When it does, run `pushback <ancestor> --by <id> --token <that claim's token> --reason "<exact defect>"`.
     - Dispatch independent ready `task` nodes in parallel waves.
   - **For `kind: gate` (Stage-2 block verification -> launched review):**
     - Run `review-gate <gate>`. The engine chooses the inputs, launches the read-only reviewer, keeps the receipt in `.receipts/`, and delivers the gate itself. It blocks until the reviewer ends, so allow several minutes. `claim` and `deliver` refuse gates.
     - Exit 0: the gate passed. Loop back to step 2.
     - `reported N finding(s)`: a finding names a node, or the block as a whole. For each node that needs repair, run `pushback <node> --by <gate> --reason "<finding ref>"`. The open finding authorises it and it cascades through intermediate nodes; a block finding covers every node it reviewed, one call per node, with no review in between. Then loop back to step 2 so each node is rebuilt with the finding in its `brief`. A pushback of a node already redelivered changed is refused: the next review covers it.
     - A finding you can show to be wrong: reopen the node the same way and redeliver it with the evidence added to its deliverable. The next launched review decides. A finding that needs a changed requirement goes to the owner with your evidence: `resolve-finding` is the owner's decision, and you never run it for them. Running the review again with nothing changed is refused.
     - `no content identity`: a node under review has nothing the engine can fingerprint (a URL deliverable with no declared files, an oversized declared tree). Save a local snapshot, list it under that node's `files` in `plan.yaml`, and run `review-gate` again.
     - `is incomplete` or `is stale`: no verdict exists. State the cause from the message (timeout, failed run, malformed verdict, input changed mid-review). Run `review-gate` again once for a transient cause or after the inputs settle; if the same cause repeats, report it to the owner as a blocker.
4. **Multi-pass Flash supervision & `max_rounds` escalation:**
   - When a `flash` builder returns early, send a concise continuation message (`send_message`) with the exact gap. When `deliver` reports that `verify` fails, that attempt is over and the node is ready again: `claim` it afresh for each repair pass (up to 2) and send the builder the exact error output.
   - If a node reaches 3 pushbacks/failures (`max_rounds` warning in `brief`), escalate that node to a larger model (`inherit` / `pro`) or release it and `add` a focused `question` node for the owner.
   - If `deliver`, `release` or `pushback` is refused because another attempt holds the node, that result belongs to a superseded attempt: discard it and continue from `show`. To take back a claim whose worker is gone, run `release <id> --attempt <attempt id from show>` and claim again; do this only for claims of your own run.
5. Record every delivery with `deliver <id> --link <path> --token <claim token> [--model <model>] [--tokens <n>] [--cost <usd>]` so `runs.jsonl` derives accurate `DagReceipt` telemetry (`rounds`, `pushbacks`, `verifyMs`, `repoRev`).
6. Add newly discovered out-of-scope work with `add` (`--files`, `--implements`, `--contracts`, `--after`, `--before`) rather than letting builders scope-creep. Loop back to step 2.
7. Finalize: run `sync-portal`, run `review`, and report each outcome awaiting the owner's verdict with its link and delivery attempt, together with any open findings and the inputs a pass did not cover. The verdict is the owner's: give the owner an immutable revision or snapshot of what is shown and the criteria it is judged against, so `accept` or `send-back` (each naming that delivery attempt) can be recorded against them. You run neither.
8. After a send-back, state back the discrepancy you understood and rework under the existing authorization. The outcome is in `ready` again with the owner's words in its `brief`. Claim it. If the defect is upstream, run `pushback <ancestor> --by <outcome> --token <that claim's token> --reason "..."` and loop back to step 2; a reopened gate needs `review-gate` again. A gate outcome's send-back is an open finding on its block: handle it as in step 3.
