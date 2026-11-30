---
name: formal-verification
description: Create or maintain formal verification and exhaustive invariant checks for high-consequence code — concurrency, retries, leases, state machines, protocol folds, parsers, and unsafe paths — using Stateright (Rust native / JSON model), TLA+/TLC (statechart), seeded DST with mutation canaries, or code-level SMT/model checkers, and resync existing verifications after code drift.
---

# Formal Verification

Check every reachable interleaving or bounded input space where a broken invariant causes real harm, keep the verification pinned to exact source symbols and a sync commit, and prove every check goes **red** on a mutation canary.

## Pick a branch

- **No formal verification exists yet for the target** -> read [CREATE.md](CREATE.md) to pick the highest-consequence target, prove one concrete invariant, verify its mutation canary, and write a cold-readable project-local verify skill.
- **Covered code changed since its last sync commit** -> read [MAINTAIN.md](MAINTAIN.md) to audit commits from the sync SHA to `HEAD`, realign the model or simulator with current code, and classify each check as **in sync**, **updated**, **bug**, or **blocked**.

## Non-negotiable rules (both branches)

1. **Let the property choose the verifier.**
   - *Rust protocols, CRDTs, actor/mandate state machines, retries, leases, lifecycle transitions* -> Prefer **Stateright (`stateright` Rust native or `elecnix/stateright` JSON model)** with zero JVM/TLC dependency whenever the protocol or state machine is Rust-native (or projects cleanly via JSON), paired with a seeded **Deterministic Simulation Test (DST)** over injected clocks, faults, and single-threaded ticks. Use TLA+/TLC rendered through the `statechart` skill when authoring standalone TLA+ specs or Mermaid counterexample statecharts.
   - *Memory safety, arithmetic bounds, bit-packing, parser or data-structure invariants* -> code-level verifier (Kani, Z3/SMT, CBMC) or bounded exhaustive generator against the real implementation — never mock harnesses or example-only unit tests.
2. **True to the code.** Every action, guard, and variable in a model maps 1:1 to a named file and symbol in the repository. An indivisible step in the model must be indivisible in the real code.
3. **Mutation canary required.** A check that has never failed proves nothing. Introduce a deliberate defect in the guarded code or model transition, confirm the check goes **red** for the exact expected reason, and restore the clean state before finishing.
4. **Findings stay findings.** When current code violates the property, replay the counterexample step-by-step against the real implementation and report it in domain and source terms. Never weaken an invariant, shrink a valid state transition, or edit product code unasked just to turn the check green.
5. **Explicit bounds and sync SHA.** Record exact model bounds, assumptions, unmodeled surfaces, covered file/symbol paths, and the last verified Git commit SHA so future runs detect drift immediately.
