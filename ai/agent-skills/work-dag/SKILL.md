---
name: work-dag
description: Plan any batch of work as a dependency graph (DAG) in one plan.yaml and run it to completion, including unattended through MCP with an orchestrator dispatching subagents, with a live dashboard that tells the owner when it's their turn. Use when someone wants to plan tonight, a project, a feature or a set of related tasks; untangle what depends on what; find what to do next; watch agents' progress; or hand a batch of work to agents to finish while they do other things. Replaces work-graph-planning.
---

# Work DAG (v2)

Lineage: Luke Hutchison's method for building Zed with agents (2026-11-02), extended in v2 with N-level `subplan` / `plan://` composition, Stage-2 adversarial `gate` nodes, 1-hop `contracts.yaml` context slicing, metered `council.py` research/critique, and Brain Portal `portal.artifact.v1` Generative UI projection. The graph (`plan.yaml` + `runs.jsonl`) is the source of truth; trackers and Portal dashboards are projections.

## The one rule

`plan.yaml` holds the work and its order. **Nothing about state is ever written there.** What happens to the work goes in `runs.jsonl` beside it, an append-only log of claims (each one a fresh attempt), deliveries (including verification timing and optional model/token/cost telemetry), launched gate reviews with their findings, cascading pushbacks, and owner acceptances. Every state and `DagReceipt` is computed dynamically from the two:

- **Delivered**: the latest delivery's link resolves (a file that exists, a URL that answers), nobody pushed it back since, and the node's optional `verify` command exits 0. For a `subplan` node, delivered iff every sink of the referenced child plan is `done`.
- **Done**: delivered. For a non-`subplan` sink (an outcome), also accepted by the plan's owner.
- **Ready**: not done, not claimed, not a `subplan` wrapper, every local and `plan://<slug>#<node>` predecessor is `done`. **Blocked**: the rest.

Four guardrails keep "done" honest without chat supervision:

1. **Deterministic Stage-1 `verify`**: Every delivery runs `verify` externally at delivery time (`verify_ms`, `verify_ok`, `repo_rev` recorded in `runs.jsonl`).
2. **Work belongs to the live attempt**: `claim` prints a one-time token and logs only its hash. `deliver`, `release` and a task's `pushback` require that token, checked before verification and again under the lock just before the event is written. A released, replaced, already-delivered or missing attempt therefore changes nothing. A dispatcher recovers a claim whose holder is gone with `release <id> --attempt <id shown by show>`; attempts have no time-based expiry.
3. **Stage-2 block-level `gate` nodes complete only through a launched review**: Rather than paying 20× overhead to run a frontier reviewer after every leaf task, place a `kind: gate` node after a cohesive block of 4–8 leaf tasks. `review-gate <gate>` is the only operation that completes one. The engine derives the inputs from the plan and the log (every ancestor back to the previous gate, with content digests), launches a read-only reviewer through `council.py`, and keeps the receipt and the reviewer's text in `.receipts/`. The gate is delivered only when the session ended successfully, its verdict is well-formed and `pass`, and the gate's claim and inputs are unchanged since launch.
   - **Incomplete is not a verdict.** A timeout, failed run, missing or malformed verdict, or an input that changed mid-review is recorded and leaves the gate open; it neither passes nor counts against the work.
   - **A finding stays open** until the delivered bytes it was raised against change and a later review passes, or the owner closes it on evidence with `resolve-finding`. Asking again with nothing changed launches nothing.
   - **An open finding authorises the pushback of the work it reviewed**: `pushback <node> --by <gate> --reason "..."` reopens the node the finding names. A finding on the block as a whole reopens every node that review covered, one call per node, with no review in between. Each pushback **cascades** across delivered intermediate nodes and releases downstream claims. A node delivered changed since the review, or added to the block after it, is newer than the finding: only a new review reopens it.
   - **A rebuttal is delivered as evidence, and the next launched review decides it.** Reopen the node under the finding and redeliver it with the evidence added to its deliverable (a reproduction, a test, the lines that handle the case); the code may stay as it is. `resolve-finding` is the owner's own decision, for a changed requirement or a finding the owner chooses to close. An agent never runs it for the owner.
   - **A review needs bytes it can identify.** Every declared file must have a content digest or be absent, and every node under review needs fingerprinted content; otherwise `review-gate` refuses before launching. Give such a node a local snapshot listed under its `files`. A URL deliverable beside declared files is allowed and reported as not covered by the pass.
   - `claim` and `deliver` refuse gates: a reviewer name supplied by a caller establishes no independence.
4. **The owner gates the outcomes**: A sink is done only when the owner, having inspected its deliverable or Portal Artifact view, runs `accept <id> --attempt <delivery attempt>` on the CLI. `send-back <id> --attempt <delivery attempt> --reason "..."` reopens it instead. Both name the delivery that was shown (`review` lists it), so a late verdict never lands on a newer result. Neither is exposed on MCP.
   - **After a send-back the executor reworks under the existing grant.** A task outcome is claimed again, and that claim's token reopens any affected predecessor with `pushback <ancestor> --by <outcome> --token ...`, cascading through gates, which then need a new launched review. A gate outcome's send-back is recorded as a finding on its block, which authorises that gate's pushbacks. An accepted outcome is not sent back: `add` follow-up work after it.

**What these guards are not.** They make the supported workflow dependable; they do not contain an agent.

- A token proves possession of the current attempt, not which person or model holds it. The dispatcher that claims for its workers holds every token.
- Anyone with a shell can still edit `runs.jsonl`, the scripts or a receipt, and `accept`, `send-back` and `resolve-finding` record the owner's name without establishing who ran them. `check` warns about a gate delivered without a review receipt and about a receipt changed since its review.
- The reviewer is read-only: it compares files with criteria and cannot run a test, open a URL or exercise a deployment. A pass refers to the fingerprinted bytes, unchanged from launch to completion, and to nothing else; the receipt lists the inputs it does not cover.
- **Acceptance is not bound to evidence by the engine.** `accept` records the owner's name and the delivery attempt, not the content, and survives later changes to the deliverable or the criterion. For each acceptance keep by hand what the flag does not hold: a retrievable immutable revision or snapshot of what was shown, the criteria at that time, and the owner's verdict in their words.

## Start: The Hutchison v2 Funnel & Metered Council

1. **Primary Reference & Metered Research (`reference.md` + `scripts/council.py research`)**: Extract primary local truth (AST, schemas, live Jira/Portal records). When external API/SDK verification is needed, run `council.py research --slug <slug> --question "..." --out-dir <plan-dir>` (`tools=["WebSearch","WebFetch"]`, isolated `CLAUDE_CONFIG_DIR`, `.receipts/<slug>.json`).
2. **Contracts & Cohesive Deep-Module Spec (`contracts.yaml` + `spec.md` with `REQ-*` IDs)**: Put shared wire schemas, TypeScript interfaces, and SQL contracts into `contracts.yaml` so leaf nodes declare `contracts: [Name]` and receive only a 1-hop slice in `brief`. Assign every atomic requirement in `spec.md` a `REQ-[A-Z0-9-]+` ID.
3. **Blind Cross-Model Council Critique & All-Pairs Matrix (`council.py critique` + `pairs.csv` with `GAP-*` IDs)**: Run `council.py critique --slug critique-fable --model claude-fable-5-2 --prompt "<critique instructions>" --target spec.md --target contracts.yaml --out-dir <plan-dir>`, fold structural fixes into `spec.md` and `contracts.yaml`, and capture cross-subsystem invariants as `GAP-[A-Z0-9-]+` rows in `pairs.csv`.
4. **Atomic Topological Steps (`plan.yaml`)**: Decompose every `REQ-*` and `GAP-*` into conflict-free leaf nodes (`kind: task | gate | subplan | input | decision | question`), run `dag.py <plan.yaml> check` until `0` hard errors and 100% `REQ`/`GAP` coverage, and publish the live projection via `dag.py <plan.yaml> sync-portal`.

## Node Kinds & Cross-Graph Composition

- `task`: Single-sitting leaf step with exclusive `files: [...]`, `implements: [...]`, optional `contracts: [...]`, and external `verify`.
- `gate`: Block-level review node, completed only by `review-gate` (a launched read-only review with a retained receipt).
- `subplan`: References a sibling plan folder via `subplan: <slug>` (`../<slug>/plan.yaml`). Non-claimable in the parent; automatically `done` (even when a sink) once all child sinks are `done`.
- `input` / `decision` / `question`: Human-owned inputs/choices (`owner` required on `input` and `decision`).
- Cross-plan edges in `after`: Use `plan://<sibling-slug>#<node-id>` to depend on a specific node in a sibling plan without duplicating shared work.

## Tools

`scripts/dag.py <plan.yaml> <verb>`, and the corresponding tools (except `accept`, `send-back`, `resolve-finding` and `sync-portal`) on `scripts/mcp_server.py`. Every verb needs PyYAML: without it `dag.py` fails at import and records nothing. `review-gate` also needs `claude_agent_sdk` and the council credential; without either, the review is recorded as incomplete.

| Verb | What it does |
|---|---|
| `check` | Validates slug format, local/cross-plan cycles, `contracts.yaml` references, 100% `REQ-*`/`GAP-*` coverage, and zero parallel `files` write conflicts. |
| `ready` | Lists ready leaf nodes, active subplans, and outcomes awaiting acceptance. |
| `show` | Prints every node in topological order with state, deliverable link, `[r=..., pb=...]`, and per-sink critical paths. |
| `brief <id>` | Emits a self-contained builder brief with 1-hop `contracts.yaml` slice, upstream links, pushbacks (`max_rounds` warning at 3+), and open review findings against the node. |
| `claim <id> --agent A` | Claims a ready node and prints its attempt id and one-time token (`gate` and `subplan` refused). `A` is a label. |
| `deliver <id> --link L --token T [--model M] [--tokens N] [--cost C]` | The live claim hands in the work: verifies link + `verify` command, records receipt telemetry (`verify_ms`, `repo_rev`, `model`, `tokens`, `cost_usd`) in `runs.jsonl`, and unlocks successors. Gates refused. |
| `review-gate <gate> [--model M] [--effort E] [--max-turns N] [--max-budget-usd U] [--timeout S]` | Launches the read-only reviewer on the engine-derived inputs and completes the gate only on a valid, fresh `pass`. Exit 0 on pass; otherwise 1 with `reported N finding(s)`, `is incomplete` or `is stale`. |
| `resolve-finding <gate> --finding F --resolution repaired\|invalid\|requirement-change --link EVIDENCE --reason R` | The owner closes a finding on evidence that resolves (CLI only). |
| `pushback <id> --by B --reason R [--token T]` | Reopens ancestor `<id>`, cascade-invalidates delivered intermediate nodes between `<id>` and `B`, and releases downstream claims. Needs the token of the live claim on `B`, or, when `B` is a gate, an open finding that covers `<id>` while `<id>`'s work is as reviewed. |
| `release <id> --token T` or `--attempt A` | Releases a claimed node undelivered: the holder by token, a recovering dispatcher by the live attempt id. |
| `review` | Lists outcomes awaiting the owner's verdict, with their links, delivery attempts and both owner commands. |
| `accept <id> [--attempt A]` / `send-back <id> --attempt A --reason R [--link EVIDENCE]` | The owner accepts the delivered outcome, or sends back the delivery that was shown so it is reworked (CLI only). A named attempt that is no longer the current delivery is refused. |
| `add <id> ...` | Adds discovered work (`--files`, `--implements`, `--contracts`, `--subplan`, `--after`, `--before`). |
| `export-artifact` / `sync-portal` | Exports declarative `portal.artifact.v1` JSON (`DagGraph`, `DagFrontier`, `DagNodeInspector`) and validates/publishes to Brain Portal via `portalctl`. |
