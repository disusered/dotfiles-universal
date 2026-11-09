---
name: work-dag
description: Plan any batch of work as a dependency graph (DAG) in one plan.yaml and run it to completion, including unattended through MCP with an orchestrator dispatching subagents. Use when someone wants to plan tonight, a project, a feature or a set of related tasks; untangle what depends on what; find what to do next; or hand a batch of work to agents to finish while they do other things. Replaces work-graph-planning.
---

# Work DAG

Lineage: Luke Hutchison's method for building Zed with agents (2026-11-02): turn the work into a long series of tiny steps in topological order over a DAG of dependencies, let agents do the steps, and watch every step's state live. The graph is the source of truth. Trackers, task lists and boards are projections; never model them here and never read state from them. Terms: Polychrome `concepts/glossary.md`.

## The one rule

`plan.yaml` holds the work and its order. **Nothing about state is ever written there.** Every state is computed:

- **Done**: the node's `verify` command exits 0, run in the plan folder, each time it is asked.
- **Ready**: not done, and every predecessor done.
- **Blocked**: not done and not ready.
- **Sink**: nothing depends on it. In a correct graph the sinks are the outcomes.
- **Claimed**: an agent is working on it right now. This is a run fact, recorded in `runs.jsonl` beside the plan by whoever dispatches work, never in the plan.

A stored status would be a second copy of these facts and would drift from them. `check` refuses `status`, `result` and timestamps in `plan.yaml`.

## Start

Ask one question, once: **what is the reference, and what counts as done?** The reference can be anything readable: a doc, a post, a task list, a conversation. If there is none, save the person's own words as `reference.md` in the plan folder. Then build the graph without further questions: anything unknown becomes a node.

## The plan

```yaml
title: Tonight, 2026-11-08
reference: reference.md
nodes:
  accounts:
    title: Claim the Herding Cats handles on TikTok and X
    kind: input                 # task | input | decision | question
    owner: carlos               # required for input and decision
    done_when: Both handles claimed with the same name and a one-line bio.
    after: []
  first-clip:
    title: Render the first El Sonidito clip
    kind: task
    done_when: A 15-30 s looping clip renders from MusicXML through CHIMERA.
    verify: test -s out/sonidito.mp4       # optional; see below
    brief: Context the builder needs, with links.
    after: [accounts, chimera-render]
```

- A **node** is one small piece of work with a checkable done condition, finishable by one agent in one sitting. It is its own record, never a pointer to a ticket elsewhere.
- **`after`** is the only edge: these must be done first.
- **`verify`** checks the work itself: a test, a file, a query, a URL that answers. When the work can't be checked by a command (a person claims a handle, someone decides), leave `verify` out: the default is `test -s evidence/<id>.md`, and whoever does the work writes there what was produced, where, and how they confirmed it.
- Something outside the work that holds a node up (a person's answer, a file someone owes, a choice nobody has made) is its own `input` or `decision` node with an owner.
- Two pieces of work are two nodes, even when alike. Shared predecessors show how they relate.

## Tools

The same verbs as a CLI (`scripts/dag.py <plan.yaml> <verb>`) and as the `work-dag` MCP server (`scripts/mcp_server.py`; every tool takes `plan`, the absolute path):

| Verb | What it does |
|---|---|
| `check` | Fails on a missing field, stored state, an unknown predecessor or a cycle. Warns when a node verifies done before its predecessors (a weak done condition or a wrong edge). Lists the sinks; read them. |
| `ready` | The dispatch list: ready nodes nobody has claimed. Says `finished` when every sink is done. |
| `show` | Every node in dependency order with its state, and the critical path to each sink. |
| `brief <id>` | A self-contained brief: done condition, how it's checked, context, what it builds on (with evidence), what it unblocks, scope, how to report back. |
| `claim <id>` | Record that an agent took a ready node. Refused if it isn't ready or is already claimed. |
| `release <id>` | End the claim when the agent returns; reports whether `verify` now passes and what became ready. |
| `add <id>` | Add work found along the way, with its edges. Refused if it breaks the graph. |

Writes take a lock, so parallel agents are safe.

## Running it

Build `plan.yaml`, run `check` until it passes and every sink is an outcome. Then either run the loop yourself or hand it to an orchestrator: [orchestrator.md](orchestrator.md) is the unattended loop for Argon dispatching Flash subagents through `gemini-mcp`.

Input and decision nodes owned by a person stay ready until that person writes their evidence; the loop never does their part for them, and keeps running everything that doesn't depend on it.
