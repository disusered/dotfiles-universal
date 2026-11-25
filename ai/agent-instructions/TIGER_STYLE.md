# TigerStyle

Adapted from [TigerBeetle's TigerStyle](https://tigerstyle.dev/) and
[`nanocodexyz/nanocode`](https://www.paradigm.xyz/writing/swarms) for swarm-scale
engineering. Design priorities are **safety, performance, and developer
experience**, in that order, with a **zero technical debt** policy: solve root
causes in design rather than layering patches.

Where upstream TigerBeetle's `TIGER_STYLE.md` prescribes prose code comments or
unit tests, `AGENTS.md` overrides it: **write zero code comments, zero doc
comments, zero unit tests, zero E2E test suites, and zero arbitrary caps**.
Names, types, and assertions carry the mental model in code; commit messages
carry rationale and measurements; Deterministic Simulation Tests (DST) and live
real-runtime checks verify behavior.

## Safety and Assertions

- **Simple, explicit control flow.** Push `if`/`switch` branching up to the
  parent function and straight-line `for`/batch loops down into pure leaf
  helpers. Split compound boolean conditions when branches have distinct
  invariants, and state invariants positively (`index < count` rather than
  `!(index >= count)`).
- **No unbounded recursion.** Walk input-shaped data (ASTs, JSON, schemas,
  graphs, protocol frames) iteratively with an explicit depth bound.
- **Assert internal invariants aggressively.** Assert preconditions,
  postconditions, return values, compile-time constant relationships, the
  **positive space** you expect, and the **negative space** that must never
  occur. Aim for at least two assertions per stateful function where meaningful.
- **Pair assertions across boundaries.** Enforce critical properties on both
  sides of every seam: before writing to storage/wire and immediately after
  reading back; before encoding and after decoding; when issuing a lease/fence
  and when committing under it.
- **Split compound assertions.** Write separate assertions (`assert(a); assert(b);`)
  so a crash names the exact broken invariant.
- **Three failure classes, never mixed and never silently hidden:**
  1. **Broken internal invariant (programmer bug):** crash/throw immediately.
     Corrupt internal state must never flow forward.
  2. **Invalid untrusted input (user, model, guest, network, disk):** return a
     typed, structured error naming what failed. Never assert on untrusted input.
  3. **Resource or bound exhaustion:** return a typed limit or backpressure
     error naming the bound reached.
  Handle every error explicitly. Never hide any of the three behind silent
  truncation, clamping, swallowed `catch` blocks, or fallback defaults.

## Explicit Limits

- **Put a real limit on everything; zero arbitrary caps.** Every loop, queue,
  buffer, payload, batch, retry schedule, concurrency pool, recursion/traversal
  depth, and timeout has a fixed upper bound.
- **Derive bounds from primary truth and measurements, never guess or copy stale
  caps.** Every constant is named for what it bounds and comes strictly from a
  verified current platform/protocol ceiling (checked against live docs or
  runtime source, never older reports or memory), an actual reproducible
  measurement, or explicit user policy.

## Types, State, and Scope

- **Make invalid states unrepresentable.** Encode implicit state machines in the
  type system: one tagged union / enum per lifecycle, where each variant carries
  only the fields valid in that phase.
- **Distinct domain quantities.** Keep `index` (0-based), `count` (1-based), and
  `size` (`count * unit_bytes`) distinct in names and conversions.
- **Smallest scope, ~70-line functions.** Declare variables as close to their
  place of check and place of use as possible (avoiding POCPOU/TOCTOU gaps),
  avoid duplicate/aliased state, keep leaf helpers pure, and split functions
  past roughly 70 lines along clean control-flow vs. computation seams.
- **Explicit options at call sites.** Pass critical configuration options
  explicitly rather than relying on library defaults that can silently drift.

## Determinism and Simulation

- **Pure, deterministic core.** Keep state machines, protocol folds, CRDTs, and
  domain logic deterministic over injected time, randomness/IDs, and
  storage/network interfaces. Never call wall-clock (`Date.now`, `new Date`,
  `SystemTime::now`), unseeded RNG/UUIDs (`Math.random`, `crypto.randomUUID`),
  ambient timers (`setTimeout`), or `process.env` directly inside core logic.
- **Deterministic iteration.** Never let randomized map/set order reach
  persisted bytes, wire payloads, SQL result sets (always include deterministic
  tie-breaking `ORDER BY`), or scheduling decisions.
- **Seeded DST + mutation canaries.** Drive stateful and concurrent systems on a
  single thread in logical ticks over simulated clocks, networks (drops,
  reorders, asymmetric delays, partitions, replays), and faulted stores. Every
  new invariant ships with a mutation canary proving the simulator catches the
  regression and reproduces from a single integer seed.

## Performance, Dependencies, and Naming

- **Mechanical sympathy upfront.** Do back-of-the-envelope bandwidth and latency
  sketches across network, disk, memory, and CPU during design. Separate control
  plane from data plane, reuse buffers on hot paths, and batch work so the
  system runs at its own pace instead of reacting per external event.
- **Minimal dependencies and thin bindings.** Prefer the standard library and
  existing workspace primitives over third-party packages. When consuming an
  upstream runtime or SDK, write thin bindings rather than porting its behavior
  by hand. Justify any new dependency in the commit message with its transitive
  size, build/bundle cost, and why existing primitives cannot serve.
- **Exact, big-endian naming.** Choose crisp domain nouns and verbs, write whole
  words without cryptic abbreviations, and place units and qualifiers last in
  descending significance (`latency_ms_max`, `latency_ms_min`, `bytes_max`,
  `bytes_read`) so related identifiers align.
