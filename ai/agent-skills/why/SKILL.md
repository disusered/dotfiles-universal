---
name: why
description: Answer why code, configuration, a threshold, or an architecture decision is shaped the way it is from primary historical records — Git history and PR threads — citing exact sources, labeling inferences, and naming what history leaves unanswered.
---

# Why

Answer design-rationale, regression-origin, and threshold questions from **recorded history**, never by inventing plausible rationales from how the code happens to look today.

## Workflow

1. **Trace the lineage from current lines back to introduction.**
   - Follow line and symbol history across renames and moves (`git log -S`, `git log -L`, `git log --follow`).
   - Read every commit message along the causal chain, from the commit that introduced the shape through subsequent fixes, reverts, and constraint changes.
2. **Pull surrounding PR and issue records.**
   - Inspect linked pull requests, review comments, and issue discussions (`gh pr view`, `gh api`) when hosted on GitHub.
3. **Separate three categories strictly in the reply:**
   - **Recorded fact:** exact claims written by the authors at the time, cited with commit SHA, PR/issue identifier, date, and brief verbatim quote.
   - **Labeled inference:** conclusions implied by the diff + surrounding constraints that no author wrote out explicitly, prefixed clearly as inference with the supporting evidence.
   - **Unanswered by the record:** aspects where commit messages and PRs are silent. State the gap plainly rather than guessing.
