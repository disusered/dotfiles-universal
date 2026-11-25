---
name: slop-clean
description: Remove AI-generated code slop, code/doc comments, agent-written unit tests and mocks, silent fallbacks, any casts, and TigerStyle violations from a diff or codebase area while preserving intended behavior.
---

# Slop Clean

Strip AI-generated slop, comments, unit-test scaffolding, and TigerStyle violations while preserving intended runtime behavior.

## Workflow

1. Inspect the diff against the user-specified target, otherwise the repository's documented target or known default branch. Use local refs; do not fetch merely for cleanup.
2. Read the surrounding code and any upstream SDK/runtime modules before editing so bindings stay thin and local conventions hold.
3. Strip slop introduced in the target scope:
   - **All code comments, doc comments, and JSDoc** (keep only required compiler or runtime directives such as shebangs or `"use client"`).
   - **All agent-written unit tests, mock harnesses, snapshot mirrors, and test-only scaffolding** (retaining only seeded Deterministic Simulation Tests, mutation canaries, and real runtime E2E suites).
   - **Silent truncation, clamping, fallback defaults, or swallowed `catch` blocks** that hide broken invariants, invalid external inputs, or resource-bound errors.
   - **Casts to `any`**, `as unknown as`, or type escapes used to dodge real state-machine or schema types.
   - **Magic numbers**, abbreviated identifiers, bespoke ports that copy upstream SDK behavior by hand, or unrequested `docs/` prose and status files.
4. Run typecheck, build, simulator/canary sweeps, and real E2E checks relevant to the touched files.
5. Report the cleanup concisely with the exact commands run and raw observed outputs.
