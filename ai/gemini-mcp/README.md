# gemini-mcp

`gemini-mcp-tool` lets any MCP harness hand a prompt to the Antigravity CLI
(`agy`), which runs it on Gemini under the Google AI Ultra plan. It is the
dispatch path for the AI subscription rebalance (Brain Portal TODO
`e8b7d286-404c-48c9-a39b-4169dfa8976e`): Claude Code reviews, `agy` does the
bulk work.

- Source: https://github.com/jamubc/gemini-mcp-tool (MIT), npm
  `gemini-mcp-tool@1.1.8`, the release that added the `agy` backend.
- The server reports `serverInfo.version` `1.1.4`. That string is stale
  upstream; the installed package is 1.1.8.

## Where it is registered

Every harness runs the same stdio command, `npx -y gemini-mcp-tool@1.1.8`,
under the server name `gemini-mcp`, with:

| Variable | Value | Why |
| --- | --- | --- |
| `GEMINI_MCP_BACKEND` | `agy` | Use the Antigravity CLI, not the retired Gemini CLI |
| `AGY_CLI_PATH` | `~/.local/bin/agy` | `agy` in zsh is a function; the server needs the binary |
| `GIT_CONFIG_GLOBAL` | `tools/git/agents/antigravity.gitconfig` | Same signing identity the `agy` function sets |
| `GEMINI_MCP_TIMEOUT` | `90` | Minutes per job; `agy` gets `--print-timeout` one minute less |

Callers wait the same 90 minutes: Codex `tool_timeout_sec = 5400`, and Pi's
`mcp.json` entry `"timeout": 5400`, which terminal Pi and Pi Durable both
read (their defaults are 60 and 300 seconds). Measured on 2026-11-08 across
344 `agy` tasks since 2026-10-18, counting only active time (gaps over five
minutes are waits for approval): median 1.4 min, 95th percentile 21 min,
longest 69 min. Whole Portal tasks took 27 to 69 minutes.

| Harness | Where | How |
| --- | --- | --- |
| Claude Code | `~/.claude.json` (user scope) | `dot.yaml` install, `claude mcp add` |
| Pi and Pi Durable | `~/.pi/agent/mcp.json` | `dot.yaml` install, `pi mcp add`, then `jq` sets `timeout` |
| Pi Durable selection | `brain-agent.service.d/iteramind-mcp.conf` | `dot.yaml` appends `gemini-mcp` to `BRAIN_AGENT_MCP` |
| Codex and ChatGPT | `ai/codex/config.toml` | tracked, linked |
| OpenCode | `ai/opencode/opencode.json` | tracked, linked |
| Antigravity (`agy` on `agy`) | `~/.gemini/config/mcp_config.json` | `ai/antigravity-cli/dot.yaml` merge |

DeepSeek Harness has no MCP client, so it is not registered. The
`installs` command runs on `rotz install`, not `rotz link`. Restart
`brain-agent.service` after it changes the drop-in, and start new sessions
in the other harnesses to load the server.

## Tools

`ask-gemini` (prompt, with `@path` file references), `brainstorm`, `ping`,
`Help`, and `fetch-chunk` for long replies.

## What we verified (2026-11-08)

- `ask-gemini` over raw MCP answered `@README.md` questions correctly in
  about 9 to 11 seconds.
- Every harness above lists the server as connected with 5 tools; Pi Durable
  logged `mcp gemini-mcp: connected, 5 tools` after a restart.
- The tool asks `agy` for `--output-format json` and reads the answer from
  stdout. It falls back to `agy`'s transcript files only when stdout is empty.

## Behavior to know

- **Flash only.** The tool never passes `--model` to `agy -p` (it hung on
  older builds), so calls run on `agy`'s default model, set to
  Gemini 3.8 Flash (Medium) in `~/.gemini/antigravity-cli/settings.json`.
  The `model` argument is ignored.
- **Permissions.** The tool runs `agy` in its default mode, not plan mode.
  Commands on the `ask` list in `ai/antigravity-cli/permissions.json` are
  refused, and so is the `deny` list. Commands on no list run without asking:
  `python3 -c 'print(1)'` ran in a test. In plan mode `agy` only writes a plan,
  so plan mode cannot do delegated coding.
- **A refused command loses the whole answer.** Headless `agy` ends the turn
  with an empty reply when it hits a command it cannot ask about. Keep
  delegated prompts explicit about which commands they may run, and widen the
  allow list for build and test commands a task needs.
- **One call at a time.** The tool queues `agy` calls, because concurrent runs
  share `agy`'s conversation bookkeeping.
- **Recursion.** `agy` can call `gemini-mcp`, which starts another `agy`.
  Nothing limits the depth; keep prompts to `agy` from asking it to delegate.
