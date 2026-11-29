---
name: sharpen
description: Deepen a task prompt before execution — surfacing what a domain expert would do unasked, the rawest primary inputs, exact methods/tools, and an external falsifier — then hand back the rewritten prompt without running it yet. Use for /sharpen or when asked to upgrade a brief before starting work.
---

# Sharpen

Make a task **deeper, never bigger**, then hand back the upgraded prompt without executing the task yet.

## Before rewriting, answer four questions concisely

1. **Expert delta:** What would a top practitioner in this exact domain check, model, or measure here that the current prompt leaves out?
2. **Rawest primary material:** What primary artifacts (specifications, upstream source, wire captures, raw traces, ledger exports, DOM/shader state) would they start from instead of pre-digested summaries?
3. **Methods and tools:** Which concrete instruments, verifiers, profilers, or algorithms fit this problem best?
4. **External falsifier:** What check independent of both your prose and the user's eyeballs proves the result is actually right?

## Rewrite the prompt

Produce a clean, copy-ready prompt incorporating all four answers:

- Instruct the executing agent to settle empirically decidable forks by prototyping or measuring against the real runtime and recommending an option from observed numbers.
- Keep genuine product, aesthetic, or policy choices that no experiment can settle explicitly with the user.
