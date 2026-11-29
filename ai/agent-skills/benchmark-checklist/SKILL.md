---
name: benchmark-checklist
description: Vet any performance measurement, speedup, regression, throughput, or latency comparison before reporting or acting on it: profile the limiter outside the timed run, match production tuning across arms, check physical bandwidth and Amdahl ceilings, count errors, interleave at least 5 A/B runs, measure end-to-end share, and prove the timed work actually executed.
---

# Benchmark Checklist

Validate every performance claim — before/after deltas, regression diagnoses, library/architecture bakeoffs, and `hillclimb` harnesses — with runtime evidence rather than code inspection.

For an explicitly requested single-run ballpark, still verify checks **4** and **7** and label the result as a single run. Choosing between competing implementations is never a ballpark.

## Pre-flight

1. Write down the exact sentence you expect to claim (`"CSV export p50 drops 30% on the 60k-row fixture"`).
2. Read the benchmark harness end-to-end: what is inside the timer, what is outside, and what is ignored.
3. Check host load (`uptime`, `nproc`). Quiet competing workloads; when ambient load cannot be eliminated, interleave arms (`A, B, A, B, ...`) and disclose host load in the report.

## Seven gates

1. **Why not 2x? (Name the limiter.)** Profile in a separate un-reported run (`perf`, `node --cpu-prof`, `py-spy`, `pidstat`, `strace -c`) so profiler overhead never contaminates reported timings, and map the bottleneck to source. Check the load generator too — if the driver saturates first, you measured the driver.
2. **Are all arms tuned to production?** Run release builds, production flags, identical dataset sizes, realistic cache warmth, batching/transaction modes, indexes, and connection pools on every arm. An arm bottlenecked on default configuration (debug build, per-row fsync, missing index) compares configurations rather than designs; tune both arms before declaring a winner.
3. **Does the arithmetic obey physical and Amdahl bounds?** Compare observed `bytes/s` and `ops/s * cost_per_op` against disk, network, memory bandwidth, and CPU cores, and compare time saved against the baseline share of the changed code. Deleting 10% of total runtime yields at most ~11.1% speedup; anything larger measured caching, short-circuiting, or skipped work.
4. **Zero silent errors and verified outputs?** Count non-2xx/error responses, timeouts, and retries explicitly, and assert output equivalence — fast rejections look like speedups, and retries look like regressions.
5. **Does it reproduce across interleaved runs?** Run at least `5` alternating iterations per arm (`A, B, A, B, ...`) so JIT warmup, page cache, and thermal drift favor neither side. Report median and full `[min, max]` range (or rank-sum statistic when close). A delta narrower than run-to-run spread is `no measurable difference`.
6. **Does it move the user-facing path?** Alongside any microbenchmark, measure the end-to-end operation a user or caller waits on under realistic concurrency and report the micro component's share of total latency.
7. **Did the work execute inside the timed window?** Prove requests reached the server, rows landed, bytes were consumed, and results were observed before the timer stopped — ruling out unawaited promises, unconsumed generators, lazy evaluation, or JIT dead-code elimination.

## Verdict format

- Lead with one verdict: **faster**, **slower**, **no measurable difference**, or **inconclusive** (mandatory whenever the limiter is unknown, an arm ran untuned, or gates 4/7 were unchecked).
- Report exact numbers with units, run count, `[min, max]` range, and the bottleneck (`"p50 41.2 ms -> 32.8 ms, median of 7 interleaved runs/side, after range [31.9, 34.6] ms, CPU-bound in UTF-8 JSON parse on 1 core"`).
