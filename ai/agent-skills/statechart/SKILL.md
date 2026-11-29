---
name: statechart
description: Model-check a TLA+ specification with TLC, project its state graph into a Mermaid statechart, and extract shortest counterexample paths for broken invariants, deadlocks, and temporal properties. Use when checking a TLA+ model, visualizing protocol or lifecycle transitions, or explaining a concurrency/state-machine bug as a concrete trace.
---

# Statechart

Run TLC against a `.tla` model and compile its reachable states and counterexamples into a reader-facing Mermaid `stateDiagram-v2` chart (`chart.mmd`) and plain-language report (`report.md`).

## Run

Work in a scratch folder outside the repository unless storing a tracked specification. Write `SPEC.tla` and `SPEC.cfg`, then invoke:

```sh
~/.agents/skills/statechart/scripts/statechart SPEC.tla [--config FILE] [--view FILE] [--out DIR]
```

- Requires Node 22.18–22.x, Node 23.6+, Bun 1.1.5+, or Deno 2.0+.
- Uses `JAVA` or `java` (Java 11+) on `PATH` when available and provisions `tla2tools.jar` (or Temurin JDK if absent) via `mise` on first run; override with `TLA2TOOLS=/path/to/tla2tools.jar` and `JAVA=/path/to/java`.
- Exit code matches the check: `0` when all rules hold, `1` when a rule breaks, `2` on specification/TLC errors.

## Author the specification

- Encode every domain guarantee as an `INVARIANT` or temporal `PROPERTY`. Add auxiliary state variables when needed to express a rule; never weaken an invariant to force a pass.
- Write `Next` as a top-level disjunction of named actions (`AcquireLease \/ CommitUnderLease \/ ExpireLease`) so TLC labels each step with its action name rather than `Next`.
- Terminal states with no outgoing step trigger `NoDeadlock` (or `CHECK_DEADLOCK` if `NoDeadlock` is already defined). Add an explicit stuttering terminal action (`Done == phase \in {"committed", "aborted"} /\ UNCHANGED vars`) and map it in `step()`.
- Keep model constants tight or supply `CONSTRAINT` / `ACTION_CONSTRAINT` bounds; TLC continues past invariant violations during graph dumps.

## Project states with a view module (`--view view.mjs`)

Map raw TLA+ variables into domain language so the chart speaks in system concepts rather than internal variable names:

- `export const state = (vars) => ...`
  - Return a `string` for a flat chart (`vars.committed ? "Committed" : "Pending"`).
  - Return a `string[]` for nested parent/child states (`[vars.connection, vars.lease]`).
  - Return a plain object (`{ Client: vars.client, Server: vars.server }`) for parallel regions; if parallel regions would misrepresent reachable transitions, the compiler automatically falls back to parent states and notes why in `report.md`.
  - TLA+ sequences arrive as 1-indexed objects (`vars.log[1]`); sets and intervals arrive as arrays.
- `export const step = (action, from, to) => ...`
  - Return a domain-level arrow label (`"lease expires"`), or `null` to hide noise transitions (never hide steps on a counterexample path, steps leaving a property lasso, or the sole exit from a state; always keep every chart state reachable from an initial state).
  - Append `[condition]` on flat/parent charts when guards depend on unshown variables; omit manual brackets for cross-region conditions in parallel charts so auto-generated `[when ...]` guards do not collide.
- Optional grouping: `export const group = (vars) => "active"`, `export const colors = { active: "teal" }` (`blue | orange | purple | yellow | teal | tan | pink`), and `export const title = "..."`.
- Aim for `<= 20` arrows by coarsening `state()` labels on equivalent non-bug states. Never merge a broken state with a clean state (`breaks` vs `mayBreak`) or merge states that break distinct invariants.

## Read and deliver results

- Below `500` distinct states (`CHART_STATES`), `chart.mmd` draws the full projected graph (`breaks`, `mayBreak`, `bugPath`, `repeats`). Above `500` states, `chart.mmd` draws only counterexample paths (or is omitted when all rules hold while `report.md` records state counts and verdicts). After the first violation, secondary rule reruns cap at `100,000` distinct states (`RERUN_STATES`); any rule past that bound appears under `Rules not checked`.
- Embed `chart.mmd` directly as a fenced `mermaid` block in Markdown or Brain Portal artifacts. When a standalone SVG or PNG file is needed, consult [references/render.md](references/render.md).
- Replay every counterexample trace step-by-step against the real implementation (live runtime or seeded DST). If the real code cannot take a counterexample step, fix the model alignment before reporting a code defect.
- Report the command run, state/step counts, broken vs holding rules, shortest counterexample steps in domain terms, and explicit model bounds/omissions.
