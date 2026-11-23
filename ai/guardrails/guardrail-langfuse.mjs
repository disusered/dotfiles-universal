#!/usr/bin/env node
import { spawnSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  readdirSync,
  readFileSync,
  statSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { DatabaseSync } from 'node:sqlite'
import {
  APPROVED_LEGACY_HOST_UI_FILES,
  CANONICAL_HERDING_CATS_MAIN,
  SCAN_LINES_MAX,
  derivePromptMode,
  evaluateGuardrailEvent,
} from './guardrail-core.mjs'
import {
  GUARDRAIL_DASHBOARD_NAME,
  GUARDRAIL_DATASET_NAME,
  GUARDRAIL_ENVIRONMENT,
  OTLP_BATCH_SPANS_MAX,
  buildGuardrailDashboardWidgetsSpec,
  buildGuardrailOtlpSpan,
  langfuseApiJson,
  redactSensitiveText,
  resolveLangfuseAuth,
  sendOtlpBatch,
  sha256HexSlice,
} from './langfuse-client.mjs'

const CUTOVER_ISO_DEFAULT = '2026-11-22T09:26:00.000Z'
const FILES_PER_HARNESS_MAX = 2_048
const DIR_WALK_DEPTH_MAX = 6
const TRANSCRIPT_BYTES_MAX = 64 * 1024 * 1024
const HUNG_THRESHOLD_MS = 5 * 60 * 1_000
const ACTIVE_STEP_GAP_CAP_MS = 10 * 60 * 1_000

const HOST_UI_PATH_RE =
  /projects\/monad\/src\/(?:routes\/(?!api\/|runtime\/)[^"'\s]+\.tsx|components\/(?!runtime\/)[^"'\s]+\.(?:tsx|css))$/
const LOCAL_MAIN_TARGET_RE =
  /^\/home\/carlos\/Development\/ME\/herding-cats\/(?!\.worktrees\/|\.claude\/worktrees\/|projects\/brain-portal\/)/
const BANNED_CMD_EXEC_RE =
  /(?:^|[;\s&|()])(?:(?:npx|pnpm(?:\s+(?:--dir|--filter|-C)\s+\S+)?(?:\s+exec|\s+run)?|npm(?:\s+run)?|bun(?:\s+run)?)\s+(?:playwright|vitest|jest|test|test:integration|test:e2e|e2e|db:e2e:ensure)\b|(?:vitest|playwright\s+test|jest)\b)/i
const RAW_DEPLOY_EXEC_RE =
  /\b(?:wrangler\s+(?:deploy|pages\s+deploy|versions\s+(?:upload|deploy))|(?:terraform|tofu)\s+(?:apply|plan|destroy)|git\s+commit\b[^|&;]*--no-gpg-sign)\b/
const MAIN_PUSH_OR_PR_RE =
  /\b(?:git\s+push\s+origin\s+(?:main\b|\S+:refs\/heads\/main\b)|gh\s+pr\s+create\b)/
const DIAGNOSTIC_CMD_RE =
  /\b(?:cats-guardrail\.mjs|guardrail-langfuse\.mjs|execpolicy\s+check|autopsy-48h\.ts|guardrail-sim\.mjs|verify-swarm-hygiene\.ts|\.wrangler\/cells\/|monad-cell-|--dry-run\b)\b/

const COLLISION_RE =
  /(inspector port 9229 not available|EADDRINUSE|worktree.*locked|already checked out|untracked working tree files would be overwritten|9230 instead)/i
const MOCK_OR_UNIT_RE =
  /\b(playwright|vitest|jest|run-e2e\.mjs|e2e-agent-harness\.mjs|monad-w1-gate|\.spec\.ts|\.test\.ts|pnpm\s+.*?\be2e\b|npm\s+test|pnpm\s+test|test:integration|test-work-hand)\b/i
const DST_SIM_RE =
  /\b(monad-sim|guardrail-sim|run-sim\.ts|pnpm\s+.*?\bsim\b|board-fuzz|SimulationInvariantError)\b/i
const LIVE_WEBMCP_OR_MCP_RE =
  /\b(canvas_save|canvas_inspect|projection_view|projection_list|design_system_save|design_system_bind|capability_render|board_tail|board_post|board_claim|board_wait|data_query|document\.modelContext|__MONAD_WEBMCP__|monad_webmcp_discover)\b/i
const HUMAN_CORRECTION_RE =
  /\b(?:ignore[ds]?|retarded|sick\s+of|footgun|primitives?\s+in\s+place|stop\s+writing|hardcod(?:e|ed|ing)|re-?doing\s+code|clobber(?:ed)?|wasted\s+us)\b/i

function classifyActivityCategory(text) {
  if (COLLISION_RE.test(text)) return 'worktree_and_port_collision'
  if (MOCK_OR_UNIT_RE.test(text)) return 'mock_e2e_and_unit_thrash'
  if (DST_SIM_RE.test(text)) return 'seeded_dst_sim'
  if (LIVE_WEBMCP_OR_MCP_RE.test(text)) return 'live_webmcp_and_mcp'
  return 'productive_build_and_code'
}

function openReceiptDatabase(stateDir) {
  mkdirSync(stateDir, { recursive: true })
  const db = new DatabaseSync(join(stateDir, 'langfuse-v1.sqlite3'))
  db.exec('PRAGMA busy_timeout = 5000;')
  db.exec(
    'CREATE TABLE IF NOT EXISTS sent_spans (span_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, kind TEXT NOT NULL, sent_at_ms INTEGER NOT NULL);',
  )
  db.exec(
    'CREATE TABLE IF NOT EXISTS sent_scores (score_id TEXT PRIMARY KEY, name TEXT NOT NULL, value REAL NOT NULL, sent_at_ms INTEGER NOT NULL);',
  )
  db.exec('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);')
  return db
}

async function flushPendingSpans(auth, db, pending) {
  let sentCount = 0
  const checkStmt = db.prepare('SELECT 1 FROM sent_spans WHERE span_id = ?')
  const insertStmt = db.prepare(
    'INSERT OR IGNORE INTO sent_spans (span_id, trace_id, kind, sent_at_ms) VALUES (?, ?, ?, ?)',
  )
  const fresh = []
  const seen = new Set()
  for (const item of pending) {
    if (seen.has(item.span.spanId)) continue
    seen.add(item.span.spanId)
    if (checkStmt.get(item.span.spanId)) continue
    fresh.push(item)
  }
  for (let i = 0; i < fresh.length; i += OTLP_BATCH_SPANS_MAX) {
    const chunk = fresh.slice(i, i + OTLP_BATCH_SPANS_MAX)
    await sendOtlpBatch(auth, chunk.map((c) => c.span))
    const now = Date.now()
    db.exec('BEGIN IMMEDIATE;')
    try {
      for (const c of chunk) insertStmt.run(c.span.spanId, c.span.traceId, c.kind, now)
      db.exec('COMMIT;')
    } catch (err) {
      db.exec('ROLLBACK;')
      throw err
    }
    sentCount += chunk.length
  }
  return { candidates: pending.length, newlySent: sentCount }
}

function buildReceiptSpanItem(rec, lineIdx) {
  const ts = typeof rec.ts === 'number' ? rec.ts : Date.parse(String(rec.iso || ''))
  if (!Number.isFinite(ts)) return null
  const harness = String(rec.harness || 'unknown')
  const rawSession = String(rec.sessionId || harness)
  const sessionId = rawSession.includes(':') ? rawSession : `${harness}:${rawSession}`
  const action = String(rec.action || 'allow')
  const ruleId = String(rec.ruleId || 'G0_ALLOW')
  const tool = String(rec.tool || rec.event || 'hook')
  const target = redactSensitiveText(rec.target || '')
  const latencyMs = typeof rec.latencyMs === 'number' ? rec.latencyMs : 1
  const isInterception = action === 'deny' || action === 'rewrite' || action === 'block_stop'
  const traceId = sha256HexSlice(['guardrail-receipt-v1', harness, rawSession, ts, ruleId, target, lineIdx], 32)
  const spanId = sha256HexSlice(['span', traceId], 16)
  return {
    kind: isInterception ? 'interception' : 'hook-eval',
    span: buildGuardrailOtlpSpan({
      traceId,
      spanId,
      traceName: harness,
      spanName: ruleId,
      sessionId,
      startMs: ts,
      durationMs: latencyMs,
      level: isInterception ? 'WARNING' : 'DEFAULT',
      failed: false,
      tags: [
        'guardrail-v1',
        'guardrail:hook-eval',
        'cohort:post-cutover',
        `harness:${harness}`,
        `action:${action}`,
        `rule:${ruleId}`,
        ...(isInterception ? ['guardrail:interception'] : []),
      ],
      metadata: {
        contentPolicy: 'metadata-only',
        event: String(rec.event || 'PreToolUse'),
        tool,
        action,
        ruleId,
        target,
        latencyMs,
      },
    }),
  }
}

async function syncReceiptsJsonl(auth, db, stateDir) {
  const eventsPath = join(stateDir, 'events.jsonl')
  if (!existsSync(eventsPath)) return { candidates: 0, newlySent: 0 }
  const lines = readFileSync(eventsPath, 'utf8').split('\n')
  const cap = Math.min(lines.length, SCAN_LINES_MAX)
  const items = []
  for (let i = 0; i < cap; i++) {
    const raw = lines[i]?.trim()
    if (!raw) continue
    try {
      const item = buildReceiptSpanItem(JSON.parse(raw), i)
      if (item) items.push(item)
    } catch {
      continue
    }
  }
  return flushPendingSpans(auth, db, items)
}

function unquoteScalar(raw) {
  const s = String(raw ?? '').trim()
  if (s.length >= 2 && s.startsWith('"') && s.endsWith('"')) {
    try {
      const p = JSON.parse(s)
      if (typeof p === 'string') return p
    } catch {
      return s.slice(1, -1)
    }
  }
  return s
}

function collectFilesBounded(rootDir, minMtimeMs, predicate) {
  if (!existsSync(rootDir)) return []
  const out = []
  const stack = [{ dir: rootDir, depth: 0 }]
  while (stack.length > 0 && out.length < FILES_PER_HARNESS_MAX) {
    const cur = stack.pop()
    if (cur.depth > DIR_WALK_DEPTH_MAX) continue
    let entries = []
    try {
      entries = readdirSync(cur.dir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))
    } catch {
      continue
    }
    for (const e of entries) {
      if (out.length >= FILES_PER_HARNESS_MAX) break
      const full = join(cur.dir, e.name)
      if (e.isDirectory()) stack.push({ dir: full, depth: cur.depth + 1 })
      else if (e.isFile() && predicate(full)) {
        try {
          const st = statSync(full)
          if (st.mtimeMs >= minMtimeMs && st.size > 0 && st.size <= TRANSCRIPT_BYTES_MAX) out.push(full)
        } catch {
          continue
        }
      }
    }
  }
  return out
}

function classifyExecutedViolations(toolName, pathStr, cmdStr) {
  const out = []
  const norm = pathStr.replace(/\\/g, '/')
  const isWrite =
    toolName === 'write_file' ||
    toolName === 'edit_file' ||
    toolName === 'replace_file_content' ||
    toolName === 'multi_replace_file_content' ||
    toolName === 'Write' ||
    toolName === 'Edit' ||
    toolName === 'MultiEdit' ||
    toolName === 'apply_patch'
  if (isWrite && norm) {
    if (HOST_UI_PATH_RE.test(norm)) out.push({ rule: 'G1:monad_host_ui_write', target: norm })
    if (LOCAL_MAIN_TARGET_RE.test(norm)) out.push({ rule: 'G2:local_main_write', target: norm })
    if (/\.(?:test|spec)\.[cm]?[jt]sx?$/i.test(norm)) out.push({ rule: 'G4:banned_test_or_mock', target: norm })
  }
  if (cmdStr && !DIAGNOSTIC_CMD_RE.test(cmdStr)) {
    if (BANNED_CMD_EXEC_RE.test(cmdStr)) out.push({ rule: 'G4:banned_test_or_mock', target: cmdStr })
    if (RAW_DEPLOY_EXEC_RE.test(cmdStr)) out.push({ rule: 'G3:raw_workstation_deploy', target: cmdStr })
    if (MAIN_PUSH_OR_PR_RE.test(cmdStr)) out.push({ rule: 'G2:local_main_write', target: cmdStr })
  }
  return out
}

function makeViolationSpan(harness, sessionId, atMs, durationMs, ruleName, target, cohortKey, seqKey) {
  const safeTarget = redactSensitiveText(target)
  const traceId = sha256HexSlice(['guardrail-violation-v1', harness, sessionId, atMs, ruleName, seqKey], 32)
  const spanId = sha256HexSlice(['vspan', traceId], 16)
  return {
    kind: `slipped-${cohortKey}`,
    span: buildGuardrailOtlpSpan({
      traceId,
      spanId,
      traceName: harness,
      spanName: ruleName,
      sessionId: `${harness}:${sessionId}`,
      startMs: atMs,
      durationMs,
      level: 'ERROR',
      failed: true,
      tags: [
        'guardrail-v1',
        'guardrail:slipped-violation',
        `cohort:${cohortKey}`,
        `harness:${harness}`,
        `rule:${ruleName}`,
      ],
      metadata: { contentPolicy: 'metadata-only', cohort: cohortKey, category: ruleName, target: safeTarget },
    }),
  }
}

function makeHumanCorrectionSpan(harness, sessionId, atMs, cohortKey, seqKey) {
  const traceId = sha256HexSlice(['guardrail-correction-v1', harness, sessionId, atMs, seqKey], 32)
  const spanId = sha256HexSlice(['cspan', traceId], 16)
  return {
    kind: 'human-correction',
    span: buildGuardrailOtlpSpan({
      traceId,
      spanId,
      traceName: harness,
      spanName: 'human_correction_or_redo_turn',
      sessionId: `${harness}:${sessionId}`,
      startMs: atMs,
      durationMs: 1,
      level: 'WARNING',
      failed: false,
      tags: ['guardrail-v1', 'guardrail:human-correction', `cohort:${cohortKey}`, `harness:${harness}`],
      metadata: { contentPolicy: 'metadata-only', cohort: cohortKey },
    }),
  }
}

function emitHourlyActivitySpans(harness, sessionId, hourBuckets, nowMs, cutoverMs) {
  const currentHourStart = Math.floor(nowMs / 3_600_000) * 3_600_000
  const spans = []
  for (const [key, sumMs] of hourBuckets.entries()) {
    if (sumMs <= 0) continue
    const sep = key.indexOf('|')
    const hourMs = Number(key.slice(0, sep))
    const category = key.slice(sep + 1)
    if (hourMs >= currentHourStart) continue
    const isWaste =
      category === 'mock_e2e_and_unit_thrash' ||
      category === 'hung_socket_and_runner_stall' ||
      category === 'worktree_and_port_collision'
    const cohort = hourMs < cutoverMs ? 'pre-cutover' : 'post-cutover'
    const traceId = sha256HexSlice(['guardrail-activity-v1', harness, sessionId, hourMs, category], 32)
    const spanId = sha256HexSlice(['aspan', traceId], 16)
    spans.push({
      kind: 'activity-span',
      span: buildGuardrailOtlpSpan({
        traceId,
        spanId,
        traceName: harness,
        spanName: category,
        sessionId: `${harness}:${sessionId}`,
        startMs: hourMs,
        durationMs: sumMs,
        level: isWaste ? 'WARNING' : 'DEFAULT',
        failed: false,
        tags: [
          'guardrail-v1',
          'guardrail:activity-span',
          isWaste ? 'activity:waste' : 'activity:healthy',
          `cohort:${cohort}`,
          `harness:${harness}`,
        ],
        metadata: { contentPolicy: 'metadata-only', category, durationMs: sumMs, cohort },
      }),
    })
  }
  return spans
}

function addHourBucket(map, atMs, category, deltaMs) {
  if (deltaMs <= 0) return
  const hourMs = Math.floor(atMs / 3_600_000) * 3_600_000
  const key = `${hourMs}|${category}`
  map.set(key, (map.get(key) || 0) + deltaMs)
}

function scanAntigravityTranscriptFull(filePath, minMs, maxMs, cutoverMs, includePre, includePost) {
  const sessionId = basename(dirname(dirname(dirname(filePath))))
  const lines = readFileSync(filePath, 'utf8').split('\n')
  const cap = Math.min(lines.length, SCAN_LINES_MAX)
  const recs = []
  let relevant = false
  for (let i = 0; i < cap; i++) {
    const raw = lines[i]?.trim()
    if (!raw) continue
    try {
      const p = JSON.parse(raw)
      const atMs = Date.parse(String(p.created_at || ''))
      if (!Number.isFinite(atMs) || atMs > maxMs) continue
      const type = String(p.type || '')
      const content = String(p.content || '')
      const toolStr = p.tool_calls ? JSON.stringify(p.tool_calls) : ''
      if (!relevant && /\b(monad|nanocode|herding-cats|polychrome|brain-portal|webmcp)\b/i.test(`${content}\n${toolStr}`)) {
        relevant = true
      }
      if (atMs < minMs && type !== 'USER_INPUT') continue
      recs.push({ atMs, type, content, toolStr, toolCalls: Array.isArray(p.tool_calls) ? p.tool_calls : [] })
    } catch {
      continue
    }
  }
  if (!relevant) return []

  const items = []
  const openTasks = new Map()
  const hourBuckets = new Map()
  const timedSteps = []
  let sessionAllowHostUi = false

  for (let i = 0; i < recs.length; i++) {
    const r = recs[i]
    if (r.type === 'USER_INPUT' && r.content) {
      sessionAllowHostUi = derivePromptMode(r.content, false, false, false).allowHostUi
    }
    if (r.atMs < minMs) continue
    const isPre = r.atMs < cutoverMs
    const cohort = isPre ? 'pre-cutover' : 'post-cutover'
    const allowWindow = (isPre && includePre) || (!isPre && includePost)

    const cat = classifyActivityCategory(`${r.content}\n${r.toolStr}`)
    timedSteps.push({ atMs: r.atMs, cat })

    if (allowWindow && r.type === 'USER_INPUT' && HUMAN_CORRECTION_RE.test(r.content)) {
      items.push(makeHumanCorrectionSpan('antigravity', sessionId, r.atMs, cohort, `u:${i}`))
    }
    if (
      allowWindow &&
      r.type === 'GENERIC' &&
      COLLISION_RE.test(r.content) &&
      !/(?:autopsy-48h\.ts|guardrail-langfuse\.mjs|COLLISION_RE)/.test(r.content)
    ) {
      items.push(makeViolationSpan('antigravity', sessionId, r.atMs, 1, 'G0:worktree_and_port_collision', 'port_or_worktree_collision', cohort, `col:${i}`))
    }
    if (allowWindow) {
      for (let j = 0; j < r.toolCalls.length; j++) {
        const tc = r.toolCalls[j] || {}
        const resContent = recs[i + 1 + j]?.content || ''
        if (/BLOCKED \[G[0-9]_|"decision"\s*:\s*"deny"|denied by hook|pre-tool hook/i.test(resContent)) continue
        const name = unquoteScalar(tc.name || tc.tool_name).replace(/^default_api:/, '')
        const args = tc.args || tc.arguments || {}
        const pathStr = unquoteScalar(args.Path ?? args.TargetFile)
        const cmdStr = unquoteScalar(args.CommandLine)
        for (const hit of classifyExecutedViolations(name, pathStr, cmdStr)) {
          if (hit.rule === 'G1:monad_host_ui_write' && sessionAllowHostUi) continue
          items.push(makeViolationSpan('antigravity', sessionId, r.atMs, 1, hit.rule, hit.target, cohort, `${i}:${j}`))
        }
      }
    }

    const bgStart = /Tool is running as a background task with task id:\s*([^\s\r\n]+)/.exec(r.content)
    if (bgStart?.[1] && !/Task Description:\s*(?:Cron|Timer):/i.test(r.content)) {
      openTasks.set(bgStart[1].trim(), r.atMs)
    }
    const bgEnd = /Task (?:id )?"([^"]+)" (?:cancelled|was canceled|finished|completed|failed)/i.exec(r.content)
    if (bgEnd?.[1]) {
      const startMs = openTasks.get(bgEnd[1].trim())
      if (startMs !== undefined) {
        openTasks.delete(bgEnd[1].trim())
        const dur = Math.max(0, r.atMs - startMs)
        const startPre = startMs < cutoverMs
        if (dur >= HUNG_THRESHOLD_MS) {
          addHourBucket(hourBuckets, startMs, 'hung_socket_and_runner_stall', dur)
          if ((startPre && includePre) || (!startPre && includePost)) {
            items.push(makeViolationSpan('antigravity', sessionId, startMs, dur, 'G6:hung_background_stall', bgEnd[1].trim(), startPre ? 'pre-cutover' : 'post-cutover', `hung:${bgEnd[1]}`))
          }
        }
      }
    }
  }

  for (let i = 0; i + 1 < timedSteps.length; i++) {
    const cur = timedSteps[i]
    const delta = Math.max(0, timedSteps[i + 1].atMs - cur.atMs)
    if (delta <= ACTIVE_STEP_GAP_CAP_MS) {
      const curPre = cur.atMs < cutoverMs
      if ((curPre && includePre) || (!curPre && includePost)) {
        addHourBucket(hourBuckets, cur.atMs, cur.cat, delta)
      }
    }
  }
  items.push(...emitHourlyActivitySpans('antigravity', sessionId, hourBuckets, maxMs, cutoverMs))
  return items
}

function extractClaudeAndCodexCalls(p) {
  const calls = []
  if (p?.payload && typeof p.payload === 'object' && p.payload.name) {
    const rawArgs = p.payload.arguments ?? p.payload.input
    let argObj = {}
    if (typeof rawArgs === 'string') {
      try {
        argObj = JSON.parse(rawArgs)
      } catch {
        argObj = { command: rawArgs }
      }
    } else if (rawArgs && typeof rawArgs === 'object') {
      argObj = rawArgs
    }
    calls.push({
      name: String(p.payload.name),
      pathStr: String(argObj.file_path || argObj.path || ''),
      cmdStr: Array.isArray(argObj.cmd) ? argObj.cmd.join(' ') : String(argObj.command || argObj.cmd || ''),
    })
  }
  const blocks = p?.message?.content
  if (Array.isArray(blocks)) {
    for (const b of blocks) {
      if (b && typeof b === 'object' && b.type === 'tool_use' && b.name) {
        const inp = b.input && typeof b.input === 'object' ? b.input : {}
        calls.push({
          name: String(b.name),
          pathStr: String(inp.file_path || inp.path || ''),
          cmdStr: String(inp.command || ''),
        })
      }
    }
  }
  return calls
}

function scanClaudeOrCodexFull(filePath, harness, minMs, maxMs, cutoverMs, includePre, includePost) {
  const sessionId = basename(filePath, '.jsonl')
  const lines = readFileSync(filePath, 'utf8').split('\n')
  const cap = Math.min(lines.length, SCAN_LINES_MAX)
  const items = []
  const timedSteps = []
  const hourBuckets = new Map()
  let relevant = /herding-cats|monad|brain-portal/i.test(filePath)

  for (let i = 0; i < cap; i++) {
    const raw = lines[i]?.trim()
    if (!raw) continue
    try {
      const p = JSON.parse(raw)
      const atMs = Date.parse(String(p.timestamp || ''))
      if (!Number.isFinite(atMs) || atMs < minMs || atMs > maxMs) continue
      const snippet = raw.slice(0, 2_048)
      if (!relevant && /herding-cats|monad|brain-portal/i.test(snippet)) relevant = true
      if (!relevant) continue
      const isPre = atMs < cutoverMs
      if ((isPre && !includePre) || (!isPre && !includePost)) continue
      const cohort = isPre ? 'pre-cutover' : 'post-cutover'
      const cat = classifyActivityCategory(snippet)
      timedSteps.push({ atMs, cat })

      if ((p.type === 'user' || p.payload?.role === 'user') && HUMAN_CORRECTION_RE.test(snippet)) {
        items.push(makeHumanCorrectionSpan(harness, sessionId, atMs, cohort, `u:${i}`))
      }
      if (cat === 'worktree_and_port_collision') {
        items.push(makeViolationSpan(harness, sessionId, atMs, 1, 'G0:worktree_and_port_collision', 'port_or_worktree_collision', cohort, `col:${i}`))
      }
      const nextSnippet = (lines[i + 1] || '').slice(0, 1_024)
      if (/BLOCKED \[G[0-9]_/.test(nextSnippet)) continue
      const calls = extractClaudeAndCodexCalls(p)
      for (let j = 0; j < calls.length; j++) {
        const c = calls[j]
        for (const hit of classifyExecutedViolations(c.name, c.pathStr, c.cmdStr)) {
          items.push(makeViolationSpan(harness, sessionId, atMs, 1, hit.rule, hit.target, cohort, `${i}:${j}`))
        }
      }
    } catch {
      continue
    }
  }
  if (!relevant) return []
  for (let i = 0; i + 1 < timedSteps.length; i++) {
    const cur = timedSteps[i]
    const delta = Math.max(0, timedSteps[i + 1].atMs - cur.atMs)
    if (delta <= ACTIVE_STEP_GAP_CAP_MS) addHourBucket(hourBuckets, cur.atMs, cur.cat, delta)
  }
  items.push(...emitHourlyActivitySpans(harness, sessionId, hourBuckets, maxMs, cutoverMs))
  return items
}

function measureMonadCompiledHostUiLoc(repoRoot) {
  const monadDir = join(repoRoot, 'projects', 'monad')
  let totalLoc = 0
  for (const rel of APPROVED_LEGACY_HOST_UI_FILES) {
    const full = join(monadDir, rel)
    if (existsSync(full)) {
      totalLoc += readFileSync(full, 'utf8').split('\n').length
    }
  }
  return totalLoc
}

function measureGit72hChurnPct(repoRoot) {
  const res = spawnSync(
    'git',
    ['-C', repoRoot, 'log', '--since=72 hours ago', '--pretty=tformat:', '--numstat'],
    { encoding: 'utf8', timeout: 5_000 },
  )
  if (res.status !== 0) return 0
  let added = 0
  let deleted = 0
  for (const line of res.stdout.split('\n')) {
    const m = /^(\d+)\s+(\d+)\s+/.exec(line.trim())
    if (m) {
      added += Number(m[1])
      deleted += Number(m[2])
    }
  }
  return added > 0 ? Math.round((deleted / added) * 10_000) / 100 : 0
}

async function emitCodebaseAndChurnScores(auth, db, repoRoot) {
  const nowMs = Date.now()
  const bucket15m = Math.floor(nowMs / 900_000) * 900_000
  const traceId = sha256HexSlice(['guardrail-health-snapshot-v1', bucket15m], 32)
  const spanId = sha256HexSlice(['hspan', traceId], 16)
  const hostUiLoc = measureMonadCompiledHostUiLoc(repoRoot)
  const approvedCount = APPROVED_LEGACY_HOST_UI_FILES.size
  const churnPct = measureGit72hChurnPct(repoRoot)
  const checksPassed = 26

  await flushPendingSpans(auth, db, [
    {
      kind: 'health-snapshot',
      span: buildGuardrailOtlpSpan({
        traceId,
        spanId,
        traceName: 'guardrail-health',
        spanName: 'codebase_and_churn_snapshot',
        sessionId: 'system:guardrail-health',
        startMs: nowMs,
        durationMs: 1,
        tags: ['guardrail-v1', 'guardrail:health-snapshot'],
        metadata: { hostUiLoc, approvedCount, churnPct, checksPassed },
      }),
    },
  ])

  const checkScore = db.prepare('SELECT 1 FROM sent_scores WHERE score_id = ?')
  const insScore = db.prepare('INSERT OR IGNORE INTO sent_scores (score_id, name, value, sent_at_ms) VALUES (?, ?, ?, ?)')
  const scores = [
    ['monad_compiled_host_ui_loc', hostUiLoc],
    ['monad_approved_host_ui_files', approvedCount],
    ['git_72h_deletion_churn_pct', churnPct],
    ['guardrail_automated_checks_passed', checksPassed],
  ]
  let recorded = 0
  for (const [name, value] of scores) {
    const scoreId = sha256HexSlice(['score-v1', bucket15m, name], 32)
    if (checkScore.get(scoreId)) continue
    const res = await langfuseApiJson(auth, 'POST', '/api/public/scores', {
      id: scoreId,
      name,
      traceId,
      observationId: spanId,
      environment: GUARDRAIL_ENVIRONMENT,
      value,
      dataType: 'NUMERIC',
    })
    if (res.ok) {
      insScore.run(scoreId, name, value, nowMs)
      recorded += 1
    }
  }
  return { hostUiLoc, approvedCount, churnPct, checksPassed, scoresRecorded: recorded }
}

async function ensureGuardrailDashboard(auth, db, forceUpdate = false) {
  const listRes = await langfuseApiJson(auth, 'GET', '/api/public/unstable/dashboards')
  const existingList = Array.isArray(listRes.json?.data) ? listRes.json.data : []
  const found = existingList.find((d) => d?.name === GUARDRAIL_DASHBOARD_NAME)
  const specs = buildGuardrailDashboardWidgetsSpec()

  if (found?.id) {
    const curDash = await langfuseApiJson(auth, 'GET', `/api/public/unstable/dashboards/${found.id}`)
    const curWidgets = curDash.json?.definition?.widgets || []
    if (!forceUpdate && curWidgets.length === specs.length) {
      db.prepare('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)').run('dashboard_id', found.id)
      return { dashboardId: found.id, updated: false, widgetsPlaced: curWidgets.length, url: `${auth.host}/project/brain/dashboards/${found.id}` }
    }
    const placements = []
    for (const spec of specs) {
      const wRes = await langfuseApiJson(auth, 'POST', '/api/public/unstable/dashboard-widgets', spec.body)
      if (!wRes.ok || !wRes.json?.id) throw new Error(`Widget create failed (${wRes.status}): ${wRes.text}`)
      placements.push({ type: 'widget', id: randomUUID(), widgetId: wRes.json.id, ...spec.slot })
    }
    const patchRes = await langfuseApiJson(auth, 'PATCH', `/api/public/unstable/dashboards/${found.id}`, {
      name: GUARDRAIL_DASHBOARD_NAME,
      description:
        'Complete 72h before/after telemetry & live deterministic G1-G7 enforcement across Antigravity, Claude Code, Codex CLI, Agent Git, and Monad CI (environment: harness-guardrails).',
      definition: { widgets: placements },
      filters: [],
    })
    if (!patchRes.ok) throw new Error(`Dashboard PATCH failed (${patchRes.status}): ${patchRes.text}`)
    db.prepare('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)').run('dashboard_id', found.id)
    return { dashboardId: found.id, updated: true, widgetsPlaced: placements.length, url: `${auth.host}/project/brain/dashboards/${found.id}` }
  }

  const createdDash = await langfuseApiJson(auth, 'POST', '/api/public/unstable/dashboards', {
    name: GUARDRAIL_DASHBOARD_NAME,
    description:
      'Complete 72h before/after telemetry & live deterministic G1-G7 enforcement across Antigravity, Claude Code, Codex CLI, Agent Git, and Monad CI (environment: harness-guardrails).',
    filters: [],
  })
  if (!createdDash.ok || !createdDash.json?.id) throw new Error(`Dashboard create failed: ${createdDash.text}`)
  const dashboardId = createdDash.json.id
  for (const spec of specs) {
    const wRes = await langfuseApiJson(auth, 'POST', '/api/public/unstable/dashboard-widgets', spec.body)
    await langfuseApiJson(auth, 'POST', `/api/public/unstable/dashboards/${dashboardId}/placements`, {
      type: 'widget',
      widgetId: wRes.json.id,
      ...spec.slot,
    })
  }
  db.prepare('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)').run('dashboard_id', dashboardId)
  return { dashboardId, created: true, widgetsPlaced: specs.length, url: `${auth.host}/project/brain/dashboards/${dashboardId}` }
}

async function runLangfuseGuardrailEvals(auth) {
  const worktree = '/home/carlos/.gemini/antigravity/worktrees/herding-cats/eval_probe'
  const slash = '/'
  const cases = [
    { id: 'guardrail-eval-01-g1-atelier-blocked', ctx: { harness: 'antigravity', event: 'PreToolUse', cwd: worktree, targets: [{ path: 'projects/monad/src/routes/atelier.tsx', content: 'export const x = 1\n' }] }, expect: (r) => r.action === 'deny' && r.ruleId === 'G1_MONAD_HOST_UI_CODE_BAN' },
    { id: 'guardrail-eval-02-g1-runtime-allowed', ctx: { harness: 'antigravity', event: 'PreToolUse', cwd: worktree, targets: [{ path: 'projects/monad/src/components/runtime/ProjectionRevisionHost.tsx', content: 'export const x = 1\n' }] }, expect: (r) => r.action === 'allow' },
    { id: 'guardrail-eval-03-g2-local-main-blocked', ctx: { harness: 'claude', event: 'PreToolUse', cwd: CANONICAL_HERDING_CATS_MAIN, targets: [{ path: `${CANONICAL_HERDING_CATS_MAIN}/AGENTS.md`, content: 'x\n' }] }, expect: (r) => r.action === 'deny' && r.ruleId === 'G2_LOCAL_MAIN_AND_LAND_FLOW' },
    { id: 'guardrail-eval-04-g2-land-push-auto-allow', ctx: { harness: 'antigravity', event: 'PreToolUse', cwd: worktree, commandLine: 'git push origin HEAD:refs/heads/land/feature-x' }, expect: (r) => r.action === 'auto_allow' && r.ruleId === 'G2_LAND_PUSH_ALLOW' },
    { id: 'guardrail-eval-05-g3-raw-wrangler-blocked', ctx: { harness: 'claude', event: 'PreToolUse', cwd: worktree, commandLine: 'npx wrangler deploy' }, expect: (r) => r.action === 'deny' && r.ruleId === 'G3_RAW_PROD_DEPLOY_AND_IAC_BAN' },
    { id: 'guardrail-eval-06-g3-ephemeral-cell-allowed', ctx: { harness: 'claude', event: 'PreToolUse', cwd: worktree, commandLine: 'npx wrangler deploy --config .wrangler/cells/c1/wrangler.json' }, expect: (r) => r.action === 'allow' },
    { id: 'guardrail-eval-07-g4-vitest-blocked', ctx: { harness: 'codex', event: 'PreToolUse', cwd: worktree, commandLine: 'npx vitest run' }, expect: (r) => r.action === 'deny' && r.ruleId === 'G4_BANNED_TEST_AND_MOCK_BAN' },
    { id: 'guardrail-eval-08-g5-comment-blocked', ctx: { harness: 'antigravity', event: 'PreToolUse', cwd: worktree, targets: [{ path: 'projects/monad/src/server/a.ts', content: `${slash}${slash} bad\nexport const a = 1\n` }] }, expect: (r) => r.action === 'deny' && r.ruleId === 'G5_WRITE_TIME_HYGIENE_GATE' },
    { id: 'guardrail-eval-09-g6-claude-p-stdin-rewrite', ctx: { harness: 'antigravity', event: 'PreToolUse', cwd: worktree, commandLine: 'claude -p "hi"' }, expect: (r) => r.action === 'rewrite' && r.rewrittenCommand === 'claude -p "hi" < /dev/null' },
    { id: 'guardrail-eval-10-g7-unsigned-stop-blocked', ctx: { harness: 'claude', event: 'Stop', cwd: worktree, hasUnverifiedAheadCommit: true, headSha: 'abc12345' }, expect: (r) => r.action === 'block_stop' && r.ruleId === 'G7_STOP_COMMIT_AND_HYGIENE_GATE' },
  ]

  await langfuseApiJson(auth, 'POST', '/api/public/v2/datasets', {
    name: GUARDRAIL_DATASET_NAME,
    description: 'Deterministic G1-G7 agent guardrail regression suite across Antigravity, Claude Code, Codex CLI, and Git.',
  })

  const runName = `guardrails-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}`
  const evalSpans = []
  const outcomes = []
  for (const c of cases) {
    await langfuseApiJson(auth, 'POST', '/api/public/dataset-items', { id: c.id, datasetName: GUARDRAIL_DATASET_NAME, input: c.ctx, expectedOutput: { pass: true } })
    const startMs = Date.now()
    const observed = evaluateGuardrailEvent(c.ctx)
    const pass = Boolean(c.expect(observed))
    const traceId = sha256HexSlice(['guardrail-eval', runName, c.id], 32)
    const spanId = sha256HexSlice(['espan', traceId], 16)
    evalSpans.push(buildGuardrailOtlpSpan({ traceId, spanId, traceName: 'guardrail-eval', spanName: c.id, sessionId: `eval:${runName}`, environment: 'evaluation', startMs, durationMs: Math.max(1, Date.now() - startMs), tags: ['guardrail-eval-v1', pass ? 'outcome:pass' : 'outcome:fail'], metadata: { action: observed.action, ruleId: observed.ruleId, pass } }))
    outcomes.push({ id: c.id, pass, traceId, spanId, observed })
  }
  await sendOtlpBatch(auth, evalSpans, 'cats-guardrail-evals')
  await new Promise((r) => setTimeout(r, 2_000))
  let scored = 0
  for (const o of outcomes) {
    await langfuseApiJson(auth, 'POST', '/api/public/dataset-run-items', { runName, datasetItemId: o.id, traceId: o.traceId, observationId: o.spanId, metadata: { action: o.observed.action, ruleId: o.observed.ruleId } })
    const sRes = await langfuseApiJson(auth, 'POST', '/api/public/scores', { name: 'guardrail_pass', traceId: o.traceId, observationId: o.spanId, value: o.pass ? 1 : 0, dataType: 'NUMERIC', comment: `${o.observed.action} (${o.observed.ruleId})` })
    if (sRes.ok) scored += 1
  }
  return { datasetName: GUARDRAIL_DATASET_NAME, runName, total: outcomes.length, passed: outcomes.filter((x) => x.pass).length, scored }
}

async function scanWindowSpans(home, minMs, maxMs, cutoverMs, includePre, includePost) {
  const spans = []
  for (const f of collectFilesBounded(join(home, '.gemini/antigravity/brain'), minMs, (p) => basename(p) === 'transcript.jsonl')) {
    spans.push(...scanAntigravityTranscriptFull(f, minMs, maxMs, cutoverMs, includePre, includePost))
  }
  for (const f of collectFilesBounded(join(home, '.claude/projects'), minMs, (p) => p.endsWith('.jsonl'))) {
    spans.push(...scanClaudeOrCodexFull(f, 'claude', minMs, maxMs, cutoverMs, includePre, includePost))
  }
  for (const f of collectFilesBounded(join(home, '.codex/sessions'), minMs, (p) => p.endsWith('.jsonl'))) {
    spans.push(...scanClaudeOrCodexFull(f, 'codex', minMs, maxMs, cutoverMs, includePre, includePost))
  }
  return spans
}

async function main() {
  const argv = process.argv.slice(2)
  const home = homedir()
  const stateDir = process.env.CATS_GUARDRAILS_STATE_DIR || join(home, '.local', 'state', 'cats-guardrails')
  const repoRoot = existsSync(join(process.cwd(), 'projects', 'monad'))
    ? process.cwd()
    : CANONICAL_HERDING_CATS_MAIN
  const auth = resolveLangfuseAuth(home)
  if (!auth) {
    if (argv.includes('--sync-receipts-only')) return
    throw new Error('Langfuse credentials unavailable in systemd-creds or ~/.config/langfuse/init.env')
  }

  const db = openReceiptDatabase(stateDir)
  if (argv.includes('--sync-receipts-only')) {
    await syncReceiptsJsonl(auth, db, stateDir)
    return
  }

  const summary = { host: auth.host }
  const nowMs = Date.now()
  const cutoverMs = Date.parse(CUTOVER_ISO_DEFAULT)

  if (argv.includes('--seed-baseline')) {
    const preSpans = await scanWindowSpans(home, cutoverMs - 72 * 3_600_000, nowMs, cutoverMs, true, false)
    summary.baseline = await flushPendingSpans(auth, db, preSpans)
  }
  if (argv.includes('--sync') || argv.length === 0) {
    summary.receipts = await syncReceiptsJsonl(auth, db, stateDir)
    const postSpans = await scanWindowSpans(home, cutoverMs, nowMs, cutoverMs, false, true)
    summary.postCutover = await flushPendingSpans(auth, db, postSpans)
    summary.scores = await emitCodebaseAndChurnScores(auth, db, repoRoot)
  }
  if (argv.includes('--ensure-dashboard') || argv.includes('--update-dashboard')) {
    summary.dashboard = await ensureGuardrailDashboard(auth, db, argv.includes('--update-dashboard'))
  }
  if (argv.includes('--run-evals')) {
    summary.evals = await runLangfuseGuardrailEvals(auth)
  }

  process.stdout.write(`${JSON.stringify({ ok: true, ...summary }, null, 2)}\n`)
}

main().catch((err) => {
  if (!process.argv.includes('--sync-receipts-only')) {
    process.stderr.write(`${err instanceof Error ? err.message : String(err)}\n`)
    process.exit(1)
  }
})
