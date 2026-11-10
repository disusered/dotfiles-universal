---
name: work-dag
description: Plan any batch of work as a dependency graph (DAG) in one plan.yaml and run it to completion, including unattended through MCP with an orchestrator dispatching subagents, with a live dashboard that tells the owner when it's their turn. Use when someone wants to plan tonight, a project, a feature or a set of related tasks; untangle what depends on what; find what to do next; watch agents' progress; or hand a batch of work to agents to finish while they do other things. Replaces work-graph-planning.
---

# Work DAG

Lineage: Luke Hutchison's method for building Zed with agents (2026-11-02): turn the work into a long series of tiny steps in topological order over a DAG of dependencies, let agents do the steps, and watch every step's state live. The graph is the source of truth. Trackers, task lists and boards are projections; never model them here and never read state from them. Terms: Polychrome `concepts/glossary.md`.

## The one rule

`plan.yaml` holds the work and its order. **Nothing about state is ever written there.** What happens to the work goes in `runs.jsonl` beside it, an append-only log of claims, deliveries, pushbacks and acceptances. Every state is computed from the two:

- **Delivered**: the latest delivery's link resolves (a file that exists, a URL that answers), nobody pushed it back since, and the node's optional `verify` command exits 0.
- **Done**: delivered. For a sink (an outcome), also accepted by the plan's owner.
- **Ready**: not done, not claimed, every predecessor done. **Blocked**: the rest.

Two gates keep "done" honest without anyone supervising the work:

- **The next node gates the one before it.** An agent opens every deliverable it builds on before starting. If one is missing, broken or not what it claims, the agent can't continue: it pushes the predecessor back with the reason, which reopens it.
- **The owner gates the outcomes.** A sink is done only when the owner, having opened its link, accepts it. It's on the CLI, never on MCP. An agent that can run commands could still accept; per-agent identities and audit logs come with Portal.

A link that doesn't resolve is refused at delivery. A note about the work is not a deliverable.

## Start: The Hutchison Funnel & Pluggable Skill Flow

Do not jump straight from a raw wish list to coarse nodes. Luke Hutchison's process works because code enforces the funnel stages, narrows ambiguity before agents touch code, and shrinks each execution node to a single sitting:

1. **Primary Reference Extraction (`reference.md`)**: Start from raw primary material (live database records, AST exports, raw design artboards/HTML, authored Polychrome records) rather than digested summaries. Apply the `domain-modeling` and `grilling` skills if terms or boundaries are unsettled.
2. **Cohesive Deep-Module Spec (`spec.md` with `REQ-*` IDs)**: Using `codebase-design`, design module seams so independent slices live in separate files (enabling conflict-free parallel execution), and synthesize the reference and codebase into one cohesive specification where every atomic requirement has a unique `REQ-[A-Z0-9-]+` identifier.
3. **Cross-Model Critique & All-Pairs Matrix (`critique.md` & `pairs.csv` with `GAP-*` IDs)**: Run independent critique passes across models (`claude -p < /dev/null`, `codex exec < /dev/null`, Gemini) on `spec.md`, fold their findings into the spec, and cross every subsystem against every other in `pairs.csv` with explicit `GAP-[A-Z0-9-]+` identifiers for non-trivial interaction invariants. Anything unknown or owed by a human becomes an explicit `question`, `decision`, or `input` node.
4. **Atomic Topological Steps (`plan.yaml`)**: Decompose every `REQ-*` and `GAP-*` into single-file, single-component leaf nodes in `plan.yaml`. Each `task` node declares:
   - `implements: [REQ-..., GAP-...]` — verified by `dag.py check` for 100% coverage of `spec.md` and `pairs.csv`.
   - `files: [/abs/path/to/file]` — verified by `dag.py check` to ensure **zero parallel write conflicts** (two incomparable unfinished `task` nodes may never share a mutable target file).
   - A self-contained `brief` with exact TypeScript types, props, CSS rules, and invariants inlined (no external shorthand like `see spec.md` or `per <id>`).

When a plan arrives with a coarse, project-sized node (because steps 2–4 were skipped for that sub-project), the coordinator runs this funnel *inside the graph* by inserting `spec` $\rightarrow$ `tiny-step` nodes before the coarse sink with `add --before <node>`.

## The plan

```yaml
title: Tonight, 2026-11-08
owner: carlos                   # who accepts outcomes; default carlos
reference: reference.md
nodes:
  accounts:
    title: Claim the Herding Cats handles on TikTok and X
    kind: input                 # task | input | decision | question
    owner: carlos               # required for input and decision
    done_when: Both handles claimed with the same name and a one-line bio.
    after: []
  sonidito-render:
    title: Render the El Sonidito hook through CHIMERA
    kind: task
    done_when: The hook renders as syllables, loops cleanly and lasts 15-30 s.
    verify: test -s "$HOME/Development/ME/chimera-vocal-synth/out/sonidito.wav"   # optional extra check
    brief: Context the builder needs, with links.
    after: [chimera-song-input]
```

- A **node** is one small piece of work with a checkable done condition, finishable by one agent in one sitting. It is its own record, never a pointer to a ticket elsewhere (`check` warns if `done_when` points to a ticket ID without a self-contained `brief`). If a node is project-sized (spanning multiple deliverables or subsystems), break it into tiny steps with `add --before <node>` before an agent claims it.
- **Verification is externalized, never run inside builder subagent loops.** Builder agents read and write files; they do not run slow test suites, repo-wide typechecks, or E2E tests in a loop. The coordinator runs verification externally—either via the node's `verify` command when `deliver` is called, or in batches across completed nodes—and sends back exact failure output if a repair is needed. Note that `verify` commands run with `cwd` set to the plan folder, so repository paths in `verify` must be absolute or `$HOME`-rooted.
- **Splitting the critical path via outcome sinks**: Because `dag.py` and `dashboard.py` compute a separate `critical_path` to each sink, model independent deliverables (e.g., the core feature outcome vs. deprecation cleanup vs. documentation/skill updates) as separate **sinks** branching off their shared prerequisites rather than funneling everything into one artificial end node. This lets Portal Projects split the critical path from parallel deliverables.
- **`after`** is the only edge: these must be done first.
- Something outside the work that holds a node up (a person's answer, a file someone owes, a choice nobody has made) is its own `input` or `decision` node with an owner.
- Two pieces of work are two nodes, even when alike. Shared predecessors show how they relate.

## Tools

`scripts/dag.py <plan.yaml> <verb>`, and the same verbs (except `accept`) on the `work-dag` MCP server (`scripts/mcp_server.py`; every tool takes `plan`, the absolute path):

| Verb | What it does |
|---|---|
| `check` | Fails on a missing field, stored state, an unknown predecessor or a cycle. Warns on a delivery whose link no longer resolves. Lists the sinks; read them. |
| `ready` | The dispatch list. Says `finished` when every outcome is accepted. |
| `show` | Every node with its state and deliverable, and the critical path to each sink. |
| `brief <id>` | A self-contained brief: done condition, context, any pushback reasons, the deliverables it builds on (open them first), what it unblocks, scope, how to deliver. |
| `claim <id> --agent A` | Take a ready node. Refused if it isn't ready or is already claimed. |
| `deliver <id> --link L` | Hand in the deliverable. Refused if the link doesn't resolve. Ends the claim; lists what became ready. |
| `pushback <id> --by B --reason R` | Node B can't build on `<id>`'s deliverable. Reopens `<id>` with the reason and releases B. Only a successor can push back. |
| `release <id>` | Give a claimed node back undelivered. |
| `review` | Outcomes delivered and waiting for the owner, with links. |
| `accept <id>` | The owner accepts an outcome. CLI only. |
| `add <id>` | Add work found along the way, with its edges. Refused if it breaks the graph. |

Writes take a lock, so parallel agents are safe.

## Watching it

`scripts/dashboard.py <plan.yaml> [--port 8765]` serves a live page at `http://127.0.0.1:8765/`: a **Your turn** list at the top (person-owned nodes that are ready, outcomes waiting for acceptance, each with the exact command to run), the graph in dependency columns with every node's state and deliverable link, and recent activity. It redraws every few seconds from the plan and the log, and raises a desktop notification (`notify-send`) whenever something new becomes your turn.

## Running it

Build `plan.yaml` and run `check` until it passes and every sink is an outcome. Start the dashboard. Then hand the loop to an orchestrator: [orchestrator.md](orchestrator.md) is the unattended loop for Argon (an `agy --mode auto` session) running each node on one of `agy`'s own Flash subagents. Person-owned nodes wait for their owner, and the loop keeps running everything that doesn't depend on them.
