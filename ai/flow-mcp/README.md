# Flow MCP (Flow Studio)

Arch Linux setup for [flow-mcp](https://github.com/GTAI-1/flow-mcp) (pinned to
commit `b64538ae8ab8d8dc1be07b7a8990554957d365bb`), a local stdio MCP server and
Web UI (`Flow Studio`) that automates Google Flow (`flow.google.com`) via
Chrome DevTools Protocol.

```sh
~/.rotz/bin/rotz install /ai/flow-mcp
```

## Runtime and environment

- Checkout & build: `~/.local/share/flow-mcp` (built with system Node `/usr/bin/node`
  via `npm ci --ignore-scripts` and `npm run build`).
- Local Chrome patch ([patch-chrome.mjs](patch-chrome.mjs)): adds Arch's
  `/usr/bin/google-chrome-stable` and `/usr/bin/chromium` to `CHROME_PATHS` and
  adds `FLOW_MCP_CDP_TARGET` support (`chromium.connectOverCDP`).
- `FLOW_MCP_CDP_TARGET=chrome`: connects directly to your running Chrome browser
  via `~/.config/google-chrome/DevToolsActivePort` (`chrome://inspect/#remote-debugging`)
  so it uses your existing signed-in Google session instead of launching a blank
  isolated profile. Unset `FLOW_MCP_CDP_TARGET` if you ever want the isolated
  `~/.flow-mcp/chrome-profile` instead.
- `FLOW_MCP_CHROME=/usr/bin/google-chrome-stable`: used by headless Chrome
  caption rendering (`flow_captions`) and fallback standalone launches.
- `/usr/bin/node`: GUI harnesses launch without `mise` on `PATH`; system Node
  satisfies `>= 22`.
- Output directory: `~/flow-mcp-out/<project>/`.
- Standalone control panel: `PATH="/usr/bin:/bin" npm --prefix ~/.local/share/flow-mcp run studio`
  (or `http://127.0.0.1:8787` whenever an MCP harness already hosts the server).

## Harness registrations

| Harness | Where | Managed by |
|---|---|---|
| Antigravity (`agy` CLI & IDE) | `~/.gemini/config/mcp_config.json` (symlinked at `~/.gemini/antigravity/mcp_config.json`) | `ai/flow-mcp/dot.yaml` & `ai/antigravity-cli/dot.yaml` |
| Claude Code | `~/.claude.json` (`user` scope) | `ai/flow-mcp/dot.yaml` (`claude mcp add`) |
| Codex | `~/.codex/config.toml` | `ai/codex/config.toml` (linked) |
| Pi (terminal) | `~/.pi/agent/mcp.json` | `ai/flow-mcp/dot.yaml` (`pi mcp add`) |

`brain-agent` (`Pi Durable`) only loads servers explicitly listed in
`BRAIN_AGENT_MCP` (`iteramind-mcp.conf`), so adding `flow` to terminal Pi does
not expose it to background Portal pets.

## Chrome remote debugging & optional tools

1. Ensure Chrome is running with remote debugging enabled at
   `chrome://inspect/#remote-debugging` (`~/.config/google-chrome/DevToolsActivePort`)
   and signed into Google Flow (`https://flow.google.com/`). Click **Allow** when
   Chrome shows its remote-debugging confirmation dialog on first connection.
2. **FFmpeg**: already installed (`/usr/bin/ffmpeg`, `/usr/bin/ffprobe`) for
   `flow_assemble`, `flow_narrate`, and `flow_captions`.
3. **Captions (`whisper.cpp`, optional)**: install `extra/whisper-cpp`
   (`sudo pacman -S --needed whisper-cpp`) if you want `flow_transcribe` or
   `flow_captions`.
4. **Narration**: local **Kokoro** voices work offline with no API key (326 MB
   model downloads on first take). For Google AI Studio TTS voices, paste a free
   key into Flow Studio's **Voice** tab (saved to `~/.flow-mcp/gemini-key` with
   mode `0600`).

## Updating

Update `FLOW_MCP_REF` in `ai/flow-mcp/dot.yaml` after reviewing upstream commits
and checking `patch-chrome.mjs` compatibility, then re-run
`~/.rotz/bin/rotz install /ai/flow-mcp` and restart active harness sessions.
