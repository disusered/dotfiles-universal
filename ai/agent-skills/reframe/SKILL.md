---
name: reframe
description: Map an unnamed or fuzzy problem onto exact domain and systems vocabulary, neighboring-field prior art, and failure modes, then rewrite the problem description in precise terms. Use for /reframe or when clarifying what kind of system or abstraction is actually being built.
---

# Reframe

Give the user the exact technical vocabulary for what they are building, starting directly from their files, code, and own words rather than summaries.

## Workflow

1. **Disambiguate candidate problem shapes.** When the user's description or code could correspond to two or three distinct problems, list each candidate with its canonical name and the observable diagnostic sign that separates them, then select the strongest fit and state why.
2. **Rank 8–12 domain terms by architectural leverage.** Order terms from the ones that most radically reshape data structures/protocols down to local refinements. For each term provide:
   - The term and a one-sentence plain-language definition.
   - The exact part of the user's description or code it names.
   - One real system, specification, or primary paper that uses it in that exact sense, with a verified URL/reference (verify every link; cut any citation you cannot confirm).
   - What naming this concept unlocks when specifying work to an agent.
3. **Borrow from 2–3 neighboring fields.** Pick adjacent disciplines (for example, database recovery, audio DSP, compilers, industrial control, typography, distributed consensus) that solved the same structural shape under different terminology. State what transfers cleanly, **where the analogy breaks**, and which terms carry back.
4. **Surface unmentioned load-bearing concerns.** Name invariants, failure modes, or lifecycle boundaries the user did not mention that experts in this problem class treat as first-order.
5. **Rewrite the brief.** Restate the user's original description concisely using the newly established vocabulary. Stop after delivering the reframed brief unless asked to build.
