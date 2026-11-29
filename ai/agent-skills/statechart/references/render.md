# Standalone Chart Rendering

`chart.mmd` uses standard Mermaid `stateDiagram-v2` syntax with `classDef` declarations for `breaks` and `mayBreak`, so it renders natively inside Brain Portal (`portal.artifact.v1` markdown blocks), Antigravity, and GitHub Markdown without external tooling.

When a standalone `.svg` or `.png` file is requested:

## Option 1: Mermaid CLI (`mmdc`)

```sh
mmdc -i chart.mmd -o chart.svg
```

## Option 2: Pele (`pele`) for large graphs (up to 500 states)

If `mmdc` struggles on dense graphs or custom light/dark CSS class styling (`blue`, `orange`, `purple`, `yellow`, `teal`, `tan`, `pink`, `breaks`, `mayBreak`, `bugPath`, `repeats`) is needed, render programmatically with `pele` outside the repository using `{ limit: 1_000_000, outputLimit: 8_000_000, maxEdges: 10_000 }` and inject `@media (prefers-color-scheme: dark)` rules with `!important` overrides for `.breaks`, `.mayBreak`, `.bugPath`, and `.repeats`.
