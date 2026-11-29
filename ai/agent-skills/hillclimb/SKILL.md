---
name: hillclimb
description: Iteratively optimize a measurable target (latency, throughput, memory, bundle size, or eval score) through disciplined single-hypothesis keep-or-revert experiments over a frozen, benchmark-checklist-vetted harness.
---

# Hillclimb

Drive sustained, multi-iteration improvement of one measurable metric through falsifiable single-variable experiments: **one hypothesis, one change, one measurement, keep or revert**. Never stack unmeasured edits.

## Workflow

1. **Ground workload and stop predicate.** Trace the target path, identify workload dimensions that move the number (input size, state cardinality, concurrency, cache state), and confirm the workload reproduces the real bottleneck. Fix one primary metric, its direction, and a stop predicate pairing a target threshold with a minimum attempt floor (`>= X% improvement over baseline and >= N iterations`, or until remaining ideas are marginal).
2. **Build, vet, and freeze the measurement harness.**
   - Construct one repeatable command that runs realistic contrasting cases, prints the primary metric plus explicit **error count** and **work-completed count**, and samples interleaved runs (`median of >= 5`).
   - Vet the baseline and harness against every gate in the `benchmark-checklist` skill before freezing it.
   - Establish the green correctness gate (typecheck, build, seeded DST + mutation canaries, and live runtime checks). Record baseline numbers before touching production code.
3. **Open a scratch decision log.** Maintain an untracked TSV (`decision.tsv` in scratch or gitignored state — never committed repo clutter) with one row per attempt: `attempt_id`, `hypothesis`, `mechanism`, `before`, `after`, `delta_pct`, `gate_status`, `verdict` (`kept | reverted`), and `limiter_note`. Read it before every iteration.
4. **Order hypotheses from cheapest structural lever to lowest-level tuning:**
   1. *Stop doing unused work* (eliminate work whose output nothing consumes).
   2. *Do it once* (hoist, memoize, precompute across invariant scope).
   3. *Do less of it* (batch, project narrower columns/payloads, bound range).
   4. *Do it later* (defer off startup or critical request path).
   5. *Move off the critical path* (amortize or background outside user wait).
   6. *Parallelize across independent seams* (only after eliminating shared mutable state).
   7. *Make the inner operation cheaper* (data layout, buffer reuse, zero-copy, SIMD/algorithmic step).
5. **Run the single-variable loop.**
   - State a concrete architectural mechanism (`"reuse pre-allocated encode buffer across frame batch"`), never vague guesswork. When testing independent hypotheses in parallel, isolate each in its own worktree.
   - Measure against the frozen harness and run the full correctness gate.
   - **Keep** only when the metric clears run-to-run noise *and* correctness + simplicity hold (keep pure simplifications that hold the number flat; revert complexity that buys noise). **Revert in full** otherwise.
   - Record every kept and reverted attempt in `decision.tsv`. Commit each accepted win as an atomic signed commit (`jj` in `.jj/` checkouts, otherwise `git commit -S` + `git verify-commit HEAD`), staging only touched files and recording reproducible before/after numbers in the commit body.
6. **Break plateaus cleanly.** After consecutive reverts, re-profile the current limiter (bottlenecks shift once the top hotspot shrinks), combine orthogonal near-misses, or rethink data layout before stopping. Never relax the stop predicate to declare victory.
7. **Report.** Give the metric and stop predicate, baseline -> final with `[min, max]` ranges and percent delta, total attempts (`kept` vs `reverted`), one line per accepted commit, scratch `decision.tsv` path, and the current remaining limiter.
