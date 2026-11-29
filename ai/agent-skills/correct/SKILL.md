---
name: correct
description: Mine recurring agent mistakes in a repository and eliminate each class structurally — architecture first, then types and actionable lints, then deterministic simulation or live checks, and prose rules last — proving each new check fails on a real past mistake.
---

# Correct

Eliminate recurring agent mistake classes so a change that compiles and passes checks from a single file's vantage point is valid across the whole repository. Assume future contributors see only the files they open, copy the nearest pattern, and take the shortest compiling path.

## Workflow

1. **Mine mistake classes (`>= 2` occurrences).** Inspect recent commits, reverts, review threads, session corrections, and `AGENTS.md` / `CLAUDE.md` rules. Group repeated errors by root mechanism rather than surface symptom.
2. **Climb the enforcement ladder from highest leverage down:**
   1. **Architecture:** give every piece of state one authoritative owner and every operation one canonical path. Hide internal modules behind explicit exports so wrong imports fail, collapse hand-synced lists into one source of truth, and delete dead or legacy patterns agents copy.
   2. **Types and static checks:** encode invariants in the type system so invalid states cannot be represented (tagged unions, branded IDs, boundary parsers). Where bad code still typechecks, add a structural lint (`ast-grep`, compiler check, CI script) whose error message names the exact replacement symbol or file; if legacy occurrences remain, ratchet so net-new occurrences fail.
   3. **Deterministic simulation or live runtime check:** verify behavioral invariants via seeded DST + mutation canary or real-runtime assertions — never brittle mock/unit tests.
   4. **Prose instruction last:** add an `AGENTS.md` rule only for irreducible human judgment calls no static or runtime check can decide.
3. **Prove each check goes red on a real past mistake.** Re-introduce each mined mistake on a scratch tree, run the exact local/CI check command, confirm it fails with an actionable diagnostic, and restore the clean fix.
4. **Retire redundant prose.** Whenever a structural check now enforces an existing rule in `AGENTS.md` or project docs, delete or tighten the prose rule in the same change so context load shrinks as structural guarantees grow.
5. **Report.** List each mistake class with commit/session evidence, the enforcement rung chosen (and why higher rungs could not hold it), the exact check command + red/green output, and any retired prose rules.
