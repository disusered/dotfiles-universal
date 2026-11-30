# Maintain Formal Verification

When covered code changes across merges or refactors without rechecking its formal model, a stale green run is dangerous: it proves a property of code that no longer exists. Edit only verification files (`*stateright*.rs`, `*sim*.rs`, `*.tla`, `*.cfg`, harnesses, and the verify skill) unless explicitly asked to fix product code.

## Outcomes

Assign every verified check one explicit verdict:

- **in sync**: no commit since the sync SHA alters modeled behavior, and the check passes.
- **updated**: covered code changed shape, the verification now matches `HEAD`, and the check passes.
- **bug**: the verification accurately models `HEAD`, and `HEAD` violates the invariant (a check may be both **updated** and **bug** when resyncing exposes a real regression).
- **blocked**: the check could not be aligned or executed; state the exact blocker.

## Workflow

1. **Locate and baseline.** Read the project-local verify skill(s) to collect each property, covered files/symbols, bounds, command, and recorded sync commit (falling back to the last commit touching the verification files if unrecorded, noted explicitly). Run each check unmodified first and record raw output before classifying anything.
2. **Audit every commit touching guarded state (`<sync-sha>..HEAD`).** Inspect diffs, commit messages, renamed/split/moved functions, and newly added writers to the same state fields. Classify each change against the model/verifier (never trusting commit summaries alone):
   - *No modeled effect* (formatting, unrelated paths).
   - *Structural drift* (an atomic step split into two, a branch/retry path changed, value domain widened) -> update the model/harness.
   - *Intentional contract change* (backed by explicit commit message, ADR, or user specification) -> update the property and cite the evidence alongside old and new wording.
   - *Potential regression* (behavior changed with no evidence the contract changed) -> keep the invariant unchanged and treat any failure as a bug candidate.
3. **Update from source before rerunning.** Align model transitions 1:1 with `HEAD` code first; never shape edits to chase a green exit code, and surface any bound reduction explicitly.
4. **Rerun and verify both directions.**
   - **On pass:** inject a scratch mutation canary targeting the updated path, confirm the check goes **red**, and revert the scratch mutation.
   - **On fail:** step through the counterexample against `HEAD` code. If a step is impossible in `HEAD`, fix the model error; if every step is reachable in `HEAD`, report the **bug** with the introducing commit SHA, domain-level counterexample trace, one-sentence harm, and reproducible check command.
5. **Advance sync metadata.** Update covered paths, bounds, commands, and the sync commit SHA (leaving **blocked** checks at their prior SHA), then execute the updated verify skill end-to-end once cold. Keep verification updates separate from product fixes.
