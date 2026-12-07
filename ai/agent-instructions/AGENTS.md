# Environment & Boundaries

Workstation: Arch Linux. Shared source symlinked to Claude Code, Codex, and Antigravity.

## Tools & Accounts

- Installed CLIs: `rg`, `ast-grep`, `jq`, `gh`, `twg`, `podman`, `uv`, `pnpm`, `bun`, `cargo`, `dotnet`.
- Atlassian (`twg`): invoke as `env TWG_CONFIG_DIR=<path> twg <command>` (operation before options). Accounts: Iteramind `/home/carlos/.config/twg/accounts/iteramind` (site `iteramind`); Odasoft `/home/carlos/.config/twg/accounts/odasoft` (site `odasoftmx`).
- VCS & signing: use `jj` only inside checkouts with `.jj/`; otherwise `git commit -S` and verify with `git verify-commit HEAD`. Harness SSH keys (`~/.ssh/agents/<harness>`) sign commits without 1Password prompts. Never disable signing or run destructive history rewrites (`rebase`, `reset --hard`, `force-push`) unless asked.

## Hard Rules

- Never run `terraform` or `tofu` locally; IaC plans and applies run in CI only.
- Zero code comments, doc comments, or JSDoc; keep only required compiler/runtime directives.
- Zero unit-test or E2E/Playwright mock suites; verify with executable specs, seeded deterministic simulations, real-runtime probes, or live browser inspection against the actual target.
- Never invent arbitrary limits or silent fallbacks; fail explicitly on invalid inputs or measured bounds.
- No memory stores, OKF lookups, ADR graveyards, or unrequested `docs/` prose. Read primary source files and live runtime state directly.
- Lead with the result and reproducible commands/outputs. Ask only when missing input materially changes the outcome.
