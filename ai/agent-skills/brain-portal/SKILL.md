---
name: brain-portal
description: Operate and deploy the private Brain Portal, its MCP server, and the connected brain-agent Pi service. Use when a request asks to deploy Brain Portal or brain-agent; validate, publish, list, or roll back a sourced infographic, table, metric view, or chart; inspect portal health; or make a bounded update to a portal workspace such as purchase research, sources, watches, observations, components, or receipts.
---

# Brain Portal

Use the portal as a visual projection and bounded workspace host. Coding
harnesses operate it through typed documents and explicit commands; the portal
is not a chatbot, an agent runtime, or a general-purpose database interface.

## Locate and Orient

1. Use `${BRAIN_PORTAL_ROOT}` when set; otherwise use
   `~/Development/ME/herding-cats/projects/brain-portal`.
2. Read `AGENTS.md` and `CONTEXT.md` in that project before changing behavior.
3. Run `pnpm portalctl help` to verify the current command surface. Do not infer
   commands from this skill when the checked-out application differs.

## Signed Stdio MCP and Provenance (Decision 0110)

- Local coding harnesses (`Antigravity`, `Claude Code`, `Codex`) connect to
  `brain-portal` over **signed stdio** (`node .../apps/mcp/dist/bin.js --portal-url http://127.0.0.1:43110 --polychrome-root ~/Development/ME/herding-cats`).
  Each session certifies an ephemeral in-memory Ed25519 run key using its
  enrolled harness key (`~/.ssh/agents/{antigravity,claude,codex}` ->
  `agent:antigravity`, `agent:claude`, `agent:codex`), registers the run via
  `POST /api/v1/agent-runs`, and signs every Portal request with RFC 9421 HTTP
  Message Signatures.
- `brain-portal-mcp.service` (`127.0.0.1:1937`, `process:portal-mcp`) serves
  `brain-agent` over loopback and hosted connectors over Cloudflare Access
  (`brain-mcp.disusered.com`). Rebuild `apps/mcp` (`pnpm --filter @brain-portal/mcp build`)
  whenever MCP tool contracts or `signer.ts` change in development before a full
  `scripts/deploy.sh` release.

## Publish a Session Document Artifact (Decision 0117)

- **Never publish `delivery` artifacts.** Do not create `purpose: "delivery"` /
  `kind: "delivery"` Session Document Artifacts or completion receipts. When
  shipping a feature or fix, show and demo the actual live working feature
  directly instead.
- Publish other structured session deliverables (`plan`, `grilling`, `handoff`,
  `explainer`, `findings`) via the `brain-portal` MCP tool `artifacts_publish`
  (or `pnpm portalctl artifact publish`) when that document kind actually fits
  the task:

- Match `purpose` to `data.sessionDocument.kind`: `plan` -> `plan`,
  `interview` -> `grilling`, `handoff` -> `handoff`,
  `explain` -> `explainer`, `research` -> `findings`.
- **No duplication in chat:** Reply in chat with **only** the returned
  `terminalLine`, the Portal link (`https://brain.disusered.com/artifacts/<slug>`),
  and 1–2 sentences. Never dump the full plan, interview, handoff, explainer, or
  research findings in chat text.
- **Hard evidence required on `findings` and completed work:** Listing file
  names, commit SHAs, unit-test counts, or narrating "I did X" is testimony,
  never evidence. Never publish a `findings` artifact or claim completion
  without reproducible execution proof from the real target environment: exact
  commands run with raw observed outputs and measurements (status codes,
  timings, byte sizes, simulator seeds and canary kills), plus real browser
  captures/DOM snapshots and live URLs under real CSP/headers for UI work.
- When `artifacts_publish` returns `verdictTaskId`, wait for Carlos's verdict
  with `artifacts_ask_result` (`taskId: verdictTaskId`) and reply to any open
  0097 passage notes (`threads_read` / `threads_reply`). Update plan step
  progress live via `artifacts_state_patch` on `path: "sessionDocument.steps.<id>"`
  (`"upcoming" | "current" | "done" | "blocked"`).

## Publish an Artifact

1. Use the Portal vocabulary consistently in prose: **artifact** (an interleaved
   or session document rendered by Portal), **reactive artifact** (an interactive
   or code-backed artifact rendered natively by default, with `?mode=frame` as
   an opt-in fallback), **collection** (a curated reference list managed with
   `notebook_catalog_*` and attached with `scene_context_*`), and **notebook**
   (reserved for IPython/Colab `.ipynb` files).
2. Express custom or reactive documents as `portal.artifact.v1` JSON (or manage
   cell-based `portal.notebook.v1` reactive artifacts through `notebooks_*`).
3. Keep `portal.artifact.v1` blocks declarative and typed. Supported block types
   are `markdown` (no raw HTML), `ui` (catalog components wired via `$state`,
   `$data`, and `$computed`), `code` (reactive JavaScript/Markdown cells),
   `metric-grid`, `table`, and `chart`, paired with optional top-level `data` and
   `initialState`. Never embed JSX, external `<script>` tags, SQL, or arbitrary
   HTML.
4. Before authoring `ui` blocks, call `artifacts_catalog_guide` to inspect
   component props, actions, and binding syntax.
5. Include at least one meaningful source before setting `state` to
   `published`. A draft may be unsourced.
6. Publish and check over MCP (recommended when connected) or via CLI:

   - **Over MCP:** Call `artifacts_publish` for session documents or custom /
     reactive `portal.artifact.v1` artifacts, then run `notebooks_evaluate` on
     reactive artifacts to verify native rendering through the UI SDK bridge.
   - **Via CLI (validated beforehand):**

     ```sh
     pnpm portalctl artifact validate --file /path/to/artifact.json
     pnpm portalctl artifact publish --file /path/to/artifact.json --actor agent:codex
     ```

Publication creates an immutable revision and advances the explicit current
pointer. Use `artifact list` to inspect revisions and `artifact activate SLUG
REVISION` for an explicitly requested rollback. Never edit a stored revision.

## Operate a Workspace

Use only the bounded `purchase` commands shown by `pnpm portalctl help`. Pass
structured inputs through `--file` or `--stdin`, never as JSON shell arguments.
Store receipts through the receipt command so path and checksum validation are
applied.

Research actions, sources, watches, and observations record decision evidence.
They do not authorize a purchase, allocate money, or infer affordability.

## Preserve Authority Boundaries

- Do not write directly to the portal PostgreSQL database.
- Do not mutate hledger, YNAB, or authored OKF Markdown through the portal.
- Treat hledger as accounting authority, authored Markdown as Brain authority,
  and staged YNAB data as read-only evidence.
- Keep exact personal finance values and receipt contents out of Git, Brain
  pages, logs, and chat summaries unless explicitly requested.
- Use the separate `financial-planning` skill when a request changes confirmed
  financial actuals, quotes, or ledger funding evidence.

## Deploy Portal, MCP, and Pi Services

When asked to deploy Brain Portal, its MCP tools, or `brain-agent`:

1. Land and sign all commits on `main` (`projects/brain-portal` and/or
   `utilities/brain-agent` in Herding Cats). `scripts/deploy.sh` exports only
   committed `main`.
2. Run `./scripts/deploy.sh` from `projects/brain-portal` (outside the sandbox
   so it can reach `~/.config/brain-portal/env` and the systemd user bus). Pass
   `--restart-agent`, `--restart-mcp`, or `--restart-all` when forcing companion
   restarts explicitly. It exports the release, runs migrations and build,
   restarts `brain-portal.service` (`127.0.0.1:43110`) and
   `brain-portal-worker.service`, waits for `:43110/api/health`, atomically
   swaps the release's MCP build into the repository checkout, restarts
   `brain-portal-mcp.service` (`127.0.0.1:1937`) when its output changed (waiting
   for `:1937/healthz` before proceeding), and restarts `brain-agent.service`
   (`127.0.0.1:43140`) when `utilities/brain-agent` changed or has uncommitted
   edits (waiting for `:43140/v1/health`). Records live in
   `~/.local/state/brain-portal/deploy/`.
3. If only `utilities/brain-agent` or `apps/mcp` changed without a full web
   release, build `apps/mcp` (`pnpm --filter @brain-portal/mcp build`) and
   restart the affected companion service(s) in order (`brain-portal-mcp.service`
   before `brain-agent.service`).
4. Deployment is complete when all four units report `active` and all three
   health probes respond:

   ```sh
   systemctl --user is-active brain-portal.service brain-portal-worker.service brain-portal-mcp.service brain-agent.service
   curl -fsS http://127.0.0.1:43110/api/health
   curl -fsS http://127.0.0.1:1937/healthz
   curl -fsS http://127.0.0.1:43140/v1/health
   ```

## Langfuse Tracing and Correlation (Decisions 0103, 0105)

- Self-hosted Langfuse runs at `https://langfuse.disusered.com` (`127.0.0.1:43150`,
  `tools/langfuse`). Service keys are provisioned via
  `utilities/langfuse/provision-credentials.mjs` into `systemd-creds` drop-ins
  (`70-langfuse.conf`) across Portal, worker, MCP, and `brain-agent`.
- Portal API routes, `portal-mcp`, `brain-agent` pet threads, and delegated
  `/v1/runs` propagate W3C `traceparent` headers and tag traces by surface and
  workload (`surface:*`, `cat:<id>`, `workload:<chat|delegated|subagent|dream>`),
  linking chat replies (`portalResponseUrl`), run IDs, and Session Document
  `slug`s. When querying via `npx langfuse-cli`, always pass
  `--host https://langfuse.disusered.com`.

## Verify

After a write, inspect the command's JSON result. For an operational check run:

```sh
pnpm portalctl health
```

Use the authenticated tailnet web surface only when visual verification is
needed. Do not bypass its Host or same-origin protections.
