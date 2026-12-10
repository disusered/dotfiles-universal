# Dotfiles

Universal dotfiles repository managed by Rotz (`dot.yaml` per module: `installs`, `links`, `depends`).

## Commands

- `~/.rotz/bin/rotz link` — apply symlinks
- `~/.rotz/bin/rotz -r link` — dry-run link plan
- `~/.rotz/bin/rotz install <module>` — install a specific module (e.g., `/ai/agent-instructions`)

## Layout

- `/tools` — CLI and desktop configs (`git`, `zsh`, `kitty`, `hyprland`)
- `/editors` — editor configs (`neovim`, `vscode`)
- `/languages` — language toolchains (`javascript`, `python`, `rust`, `go`, `dotnet`, `ruby`, `lua`)
- `/ai` — harness instructions (`ai/agent-instructions/AGENTS.md`), skills (`ai/agent-skills`), and CLI configs (`claude`, `codex`, `antigravity-cli`)
- `/lib`, `/arch`, `/packages`, `/modules` — OS/platform modules

Never run Terraform or OpenTofu locally; `cat-infra` applies via GitHub Actions.
