---
name: work-dag
description: Plan a batch of work with its owner as a dependency graph, have the owner seal what it promises, then run it to completion with agents, launched reviews, written handoffs and the owner's verdict on each outcome, measured in Langfuse. Use to plan a release or project from a contract, roadmap or request; to run or resume a plan.yaml; to find what is ready or what needs the owner; to review or accept delivered work; or to evaluate a reviewer, prompt or model setting against fixed cases.
---

# Work DAG (v3)

A batch of work is a graph in `plan.yaml`. What happens to it is an append-only log, `runs.jsonl`, beside the plan. Every state is computed from the two, so the plan, the dashboard, the Portal view, the current-status file and the Langfuse traces can never disagree with the log.

Lineage: Luke Hutchison's method for building Zed with agents, then five runs of Carlos's own. Each rule below exists because a run failed without it.

## Three jobs, three sessions

Planning with the owner, running the plan, and reviewing the work are different jobs. A session that does two of them grades its own work, so each is a separate session with its own file:

| Job | Read | It ends when |
|---|---|---|
| Plan the release with the owner | [`planner.md`](planner.md) | the owner runs `seal` |
| Run the sealed plan | [`orchestrator.md`](orchestrator.md) | every outcome has the owner's verdict |
| Review a block of work | nothing: `review-gate` launches and briefs the reviewer | the engine records its verdict |

A worker that builds one node reads only its `brief`.

## The one rule

`plan.yaml` holds the work and its order. State is never written there. Claims, deliveries, reviews, findings, pushbacks, the owner's seal and the owner's verdicts are events in `runs.jsonl`:

- **Delivered**: the latest delivery's link resolves, nothing reopened it since, and the node's `verify` command exits 0. A `subplan` node is delivered when every outcome of its child plan is done.
- **Done**: delivered; for an outcome (a node nothing depends on), also accepted by the owner.
- **Ready**: every predecessor is done and nobody holds a claim. **Blocked**: the rest.

## What keeps "done" honest

1. **The owner's seal.** `seal` records what the plan promises: the release documents (`release.md`, `spec.md`, `contracts.yaml`, `pairs.csv`), every outcome with its criterion, and every requirement. The seal is checked when work is claimed, again at the moment a delivery is recorded, and when a review completes. The task plan may change afterwards. The promises may not: a plan that no longer matches its seal stops dispatching until it is restored or the owner seals the change. `add` refuses work placed after a sealed outcome, because that would turn a promise into an intermediate step. A plan with `seal: required` at its top level dispatches nothing until it is sealed.
2. **A check that exercises the work.** `deliver` runs the node's `verify` command and records the result. `check` names a task with no `verify`, and one whose `verify` only tests that a file or string exists.
3. **Work belongs to the live attempt.** `claim` prints a one-time token and logs only its hash. `deliver`, `release` and a task's `pushback` need that token. A released, replaced or already delivered attempt changes nothing.
4. **A written handoff.** A task or question is delivered with the worker's handoff file, `handoffs/<node>.<attempt>.md`, with five sections: Result, Evidence, Decisions, Open, Next. The engine refuses a missing file, an empty section and the untouched template. A chat reply is lost with its session; the handoff is what the reviewer, the next worker and the owner read. A changed handoff is changed work, so a builder answers a finding it believes is wrong by adding its evidence there.
5. **A launched review completes a gate.** `review-gate` derives the inputs from the plan and the log, launches a read-only reviewer in its own session, keeps the receipt and the reviewer's text under `.receipts/`, and delivers the gate only on a well-formed `pass` while the gate's claim and inputs are unchanged. `claim` and `deliver` refuse gates.
   - A timeout, a failed run, a malformed verdict or an input that changed mid-review is **incomplete**: it neither passes nor counts against the work.
   - A reviewer's finding stays open until its work changes and a later review does not raise it again. A finding from the owner's send-back, or from work reopened downstream, stays open until a review passes. The owner can close any finding with `resolve-finding`. The same bytes are never reviewed twice.
   - **Every finding is answered.** A finding holds the gate until it is repaired or the owner closes it with a reason, whatever its tag. The tag (`important`, `nit`, `pre-existing`) tells whoever answers it what kind it is; it is never a way through.
   - **Review converges.** From the second round the reviewer is told which files changed, judges those and the open findings, tags each finding, and reports a defect as its class so that one repair covers every instance. The first review is told none of this: wording about rounds, tags and classes in the first round came with fewer known defects found, so it starts in the second. A gate gets three rounds of findings (`review_rounds:` on the gate or the plan changes that). After the last, no review is launched: the gate goes to the owner with its findings open, and only the owner's `resolve-finding` or `allow-reviews <gate> --rounds N --note "..."` moves it.
   - These rules follow Anthropic's [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/). Where that post is silent, this engine sends the decision to the owner. Change these rules by reading that post first, and rescore the reviewer with `evals.py` whenever its prompt, tools or model change.
   - An open finding lets `pushback <node> --by <gate>` reopen the node it names. A finding on the whole block covers each node that review inspected, one call per node.
   - A gate that had passed work which is later reopened from downstream gets a finding that carries the reason, so its next review knows why and waits for changed work.
   - The owner's send-back of an outcome that is a gate reaches every ancestor as it was shown, including work above an earlier gate.
   - Every reviewed node needs content the engine can fingerprint: a local file or folder listed under its `files`. A URL beside declared files is allowed and reported as not covered.
6. **The owner's verdict on each outcome.** After inspecting the delivered outcome, the owner runs `accept <id> --attempt <delivery attempt>` or `send-back <id> --attempt <delivery attempt> --reason "..."`. Both name the delivery that was shown, so a late verdict never lands on a newer result. After a send-back the executor reworks under the existing grant. When the owner delegates the keystroke, `accept --note "<owner's words>" --agent <who ran it>` records that.

The owner's commands (`seal`, `accept`, `send-back`, `resolve-finding`, `allow-reviews`) are on the CLI only, not on MCP.

## What these guards are not

They make the supported workflow dependable; they do not contain an agent.

- A token proves possession of the current attempt, not which person or model holds it.
- Anyone with a shell can edit `runs.jsonl`, the scripts or a receipt. The owner's commands record the owner's name without establishing who typed them. `check` warns about a gate delivered without a review receipt and about a receipt changed since its review.
- A reviewer cannot change the work, and its pass refers to the fingerprinted bytes and nothing else. How far it is confined depends on the harness. On Claude Code it has three file tools and can read only the plan folder and the folders under review. On Codex it runs in a read-only sandbox with a shell: it can run commands that only read, and it can read any file the account can read. Neither can exercise a deployment. Evidence that something runs comes from `verify` commands and from the demonstration the owner sees.
- `accept` records the delivery attempt, not the content. For each acceptance keep a retrievable snapshot of what was shown, the criteria at that time and the owner's words.

## Node kinds

- `task`: one sitting of work with exclusive `files`, `implements` (requirement ids), optional `contracts`, and a `verify` command.
- `gate`: a review of the block of work before it, completed only by `review-gate`. Place one after each cohesive block and before each outcome.
- `subplan`: a sibling plan folder (`subplan: <slug>`), done when that plan's outcomes are done.
- `input` / `decision`: something the owner supplies or chooses (`owner` required). `question`: something an agent must find out.
- `after` lists predecessors: local ids, or `plan://<sibling-slug>#<node-id>` for a node in another plan.

## Commands

`python3 scripts/dag.py <plan.yaml> <verb>`; the same operations, minus the owner's, are MCP tools on `scripts/mcp_server.py`. Every verb needs PyYAML.

| Verb | What it does |
|---|---|
| `check` | Validates the graph, requirement coverage, parallel write conflicts and the seal. Exit 1 on a hard failure. |
| `status` | The current view in plain language, the owner's actions first. Also written to `current.md` on every event. |
| `ready` / `show` | The dispatch list / every node with its state and the critical path to each outcome. |
| `brief <id>` | A self-contained brief for one node: criterion, contracts slice, upstream deliverables, open findings, and where to write the handoff. |
| `claim <id> --agent A` | Takes a ready node; prints the attempt id and its one-time token. |
| `deliver <id> --link L --token T [--session S --harness H --effort E]` | Hands in the work with its handoff. `--session` names the worker's transcript, receipt or session id, and usage is measured from that record. |
| `review-gate <gate> [--harness H --model M --effort E]` | Launches the reviewer and records its verdict. `--harness claude-code` (default) and `codex` run on their signed-in subscriptions; `agent-sdk` runs on a metered API key. Exit 0 on pass. |
| `pushback <id> --by B --reason R [--token T]` | Reopens ancestor `<id>` and cascades through the nodes between. Needs `B`'s claim token, or an open finding when `B` is a gate. |
| `release <id> --token T` or `--attempt A` | Gives a node back undelivered: the holder by token, a recovering dispatcher by attempt id. |
| `add <id> ...` | Adds work found along the way, before the outcome it serves. |
| `review` | Outcomes waiting for the owner, with the two commands for each. |
| `seal`, `accept`, `send-back`, `resolve-finding`, `allow-reviews` | The owner's commands. |
| `export-artifact` / `sync-portal` | The Brain Portal view of the graph. |

## Measuring a run

Decisions about models, effort, harnesses and how finely to split work are made from data, so every run records it.

- **Usage comes from the session's own record.** `deliver --session` reads a Claude Code transcript or subagent transcript, a Codex rollout, or an SDK receipt (`scripts/usage.py`). Unknown usage stays unknown; a cost is recorded only when the record states one, with its basis. Counts a dispatcher types (`--tokens`, `--cost`) are kept beside the measurement, never in place of it: the status file, the Portal view and Langfuse all show a cost with the basis its record states, and label a typed figure as typed. A list-price estimate of a subscription session, where nothing was charged, keeps that basis everywhere and is totalled apart from metered cost. A review is recorded under the model that ran it, when the launcher can tell.
- **`scripts/telemetry.py export <plan.yaml>`** sends each ended attempt to Langfuse as a trace, and each judgment as a score: `dag_verify`, `dag_handoff`, `dag_review_verdict`, `dag_review_findings`, `dag_review_round`, `dag_reopened`, `dag_owner_verdict`. It sends identifiers, states, timings, usage and cost, and no plan text. Each span is sent once per Langfuse instance; a send that may not have arrived is reported as unconfirmed, not repeated. `telemetry.py readback <plan.yaml>` compares what Langfuse holds with the log, by observation id and score value, and fails if an ended attempt was never exported. Run both at each wave boundary. The destination is `LANGFUSE_BASE_URL`, by default the self-hosted instance.
- **`scripts/evals.py`** replays fixed cases against one configuration, scores the results by rule, and compares runs. Evaluate a reviewer, prompt or setting before trusting it or changing it to save cost; `evals.py --help` describes the cases file. A plan for an AI feature owes its own cases the same way: name them in the release document and make their scores part of the outcome's criterion.
