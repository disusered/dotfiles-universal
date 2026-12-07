# Pi

This module installs terminal Pi; Antigravity, Claude Code, and Codex stay the
coding harnesses. The Brain Portal pets (Whiskas, Nene, Chipis, Petufet,
Remache) run in Herding Cats' `brain-agent` service on Pi Durable, keeping
per-thread conversations and transcript logs in `~/.optchat/profiles/<name>/`.

## Extensions

- `pi-notify@1.4.0`, `@bacnh85/pi-checkpoint@0.1.9`: pinned npm packages.
- `pi-claude-code` (MIT): adds the "Claude Code Subscription (Experimental)"
  provider, which sends model requests through the `claude` CLI on the
  current Claude Code login. Installed from git, pinned to reviewed commit
  `d5b5e04`. Reviewed: no runtime dependencies, no `eval`, no credential
  reads; it only spawns `claude`, and its relay listens on 127.0.0.1 and
  forwards only to `https://api.anthropic.com`.

`dot.yaml` registers the `brain-portal` MCP server over HTTP on its loopback
service (`http://127.0.0.1:1937/v1/mcp`).

## themes

`themes/cats.json.tera` is a cfg template (`pi-theme` in `cfg/templates.toml`).
It renders `themes/cats.json` from the active cfg flavor, primary, and secondary
colors, so changing them through cfg recolors Pi as well. `dot.yaml` links this
directory to `~/.pi/agent/themes`, and Pi's `"theme": "cats"` setting selects it.
Pi hot-reloads the active theme file, so no reload command is needed.

The roles follow the Herding Cats tokens in `packages/tokens/theme.css`: base,
mantle, and surface0 for the page and panels, overlay2 for dim text, and the
cfg primary as the accent. The `latte` flavor renders a light theme; every
other flavor renders a dark one. The tool success, tool error, and search-match
backgrounds blend green, red, and yellow into base at 16%. Pi does not paint the
terminal background, so panels assume a terminal themed with the same flavor.
