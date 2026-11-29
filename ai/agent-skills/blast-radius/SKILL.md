---
name: blast-radius
description: Determine what a diff or change could break beyond the touched files, isolate the core invariant its safety depends on, and prove that invariant by running real code rather than listing callers.
---

# Blast Radius

Find cross-cutting breakage that symbol search misses before a change ships, isolate **the one fact the change's safety depends on**, and prove that fact against real code.

## Five-rung proof ladder

Push every critical safety assumption as far down this ladder as practical and state explicitly which rung it reached:

1. **Unverified assertion** — worthless alone; mark `unproven`.
2. **Primary source line** — exact `file:line` in this repository or the pinned upstream dependency's actual source.
3. **Unreachability trace** — step-by-step control/data trace showing the failure path cannot execute.
4. **Executable probe** — a scratch script or DST check importing the real module/library and asserting the behavior directly.
5. **Live runtime proof** — reproduced against the running service, database, or browser session.

## Workflow

1. **Read the diff and unstated behavioral shift.** Inspect added, changed, and deleted symbols, commits, and subtle side effects (ordering, error propagation, defaults, resource lifetimes).
2. **Name the single load-bearing safety fact.** Most subtle diffs are safe only if one concrete invariant holds (`"evict() drops only entries whose refcount is already 0"`). Concentrate effort on falsifying or proving that invariant rather than writing speculative risk prose.
3. **Trace past grep boundaries.**
   - Read the pinned version (and any local patches) of upstream libraries called on the path.
   - Trace execution timing: microtask queues, cancellation/teardown order, transaction boundaries, and concurrent readers/writers.
   - Trace implicit contracts: wire formats, JSON payloads, SQL columns/indexes, persisted bytes read by another process/language, environment flags, and consumers multiple hops downstream.
4. **Prove the load-bearing fact (Rung 4 or 5).** Run a minimal probe against the real code or live runtime and capture exact command output. Clean up any temporary scratch files afterward.
5. **Deliver the verdict.**
   - **Behavioral delta:** what changed, including non-obvious runtime effects.
   - **Load-bearing safety fact:** the invariant, the proof rung reached (`1–5`), and raw execution output (or `unproven` if unverified).
   - **Confirmed risks:** exact failure mechanism, `file:line`, likelihood/severity, and reproduction command.
   - **Cleared surfaces:** paths inspected and proven safe, with `file:line` or probe evidence (an empty `rg` search on a verified symbol counts when cited).
