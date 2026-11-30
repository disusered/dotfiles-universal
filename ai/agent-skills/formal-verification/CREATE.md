# Create Formal Verification

## Workflow

1. **Select the highest-consequence target.** Inspect the codebase (or start at the user-named subsystem) and locate the strongest promise whose violation corrupts state, loses data, leaks authority, or deadlocks under rare interleavings. Ask the user only what source code cannot answer.
2. **Build the model or verifier against real symbols.**
   - Map every state variable, guard, and atomic transition directly to exact repository files and functions.
   - State the invariant and the user-visible harm of breaking it in one plain sentence each.
   - Keep runs fast enough (`seconds`, single command, pinned tool version) to run on every relevant change. Use Stateright (Rust native binary or `elecnix/stateright` JSON CLI) + seeded DST for Rust stateful protocols, or `statechart` when checking TLA+/TLC specs so invariant violations produce shortest-path counterexamples.
3. **Evaluate current behavior.**
   - If the check fails on `HEAD`, replay each counterexample step against the real code to rule out modeling bugs; keep confirmed code defects as reported findings without weakening the property.
4. **Prove sensitivity with a mutation canary.**
   - Inject a minimal scratch mutation into the real code (or into the model if the verifier operates on an extracted TLA+ spec) that violates the guarded invariant (drop a fence check, reorder two operations, widen a bound).
   - Run the verification command exactly as a cold agent would and confirm it goes **red** with a counterexample naming the broken rule.
   - Revert the scratch mutation and rerun to confirm the baseline verdict returns.
5. **Write the project-local verify skill.**
   - Create `.agents/skills/<verify-area>/SKILL.md` (with valid `name` and `description` frontmatter, zero placeholders, and real repo commands/paths) recording:
     - The invariant and harm statement.
     - Covered files and functions, explicit bounds/assumptions, and what is excluded.
     - The exact verification command (referencing `statechart` by skill name for TLA+ outputs rather than hardcoding internal script flags).
     - How to distinguish a real code bug from model drift and how to advance the recorded **sync commit SHA** (`git rev-parse HEAD`) only after confirming code-to-model alignment.
6. **Hand off.** Report the verified property, tool choice, explicit bounds, raw command output, mutation-canary proof, uncovered surfaces, and pointer to the `formal-verification` maintain workflow for post-merge drift audits.
