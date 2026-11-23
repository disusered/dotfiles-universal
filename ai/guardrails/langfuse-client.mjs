import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { assertInternalInvariant } from './guardrail-core.mjs'

export const LANGFUSE_HOST_DEFAULT = 'https://langfuse.disusered.com'
export const GUARDRAIL_ENVIRONMENT = 'harness-guardrails'
export const GUARDRAIL_DASHBOARD_NAME = 'Brain · agent guardrails'
export const GUARDRAIL_DATASET_NAME = 'agent-guardrails-evals-v1'
export const OTLP_BATCH_SPANS_MAX = 100
export const HTTP_TIMEOUT_MS_MAX = 20_000

const SECRET_REDACT_RE =
  /(?:sk-[A-Za-z0-9_-]{12,}|pk-lf-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._~+/=-]+|postgres(?:ql)?:\/\/[^/\s@]+@)/gi

export function sha256HexSlice(parts, hexChars = 32) {
  assertInternalInvariant(hexChars === 16 || hexChars === 32, 'hexChars must be 16 or 32')
  return createHash('sha256')
    .update(JSON.stringify(parts))
    .digest('hex')
    .slice(0, hexChars)
}

export function redactSensitiveText(raw) {
  return String(raw || '')
    .replace(SECRET_REDACT_RE, '[REDACTED]')
    .slice(0, 240)
}

function readSystemdCredIfPresent(home, slug) {
  const credPath = join(home, '.config', 'brain-langfuse', 'credentials', `${slug}.cred`)
  if (!existsSync(credPath)) return ''
  try {
    return execFileSync('systemd-creds', ['decrypt', '--user', `--name=${slug}`, credPath, '-'], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: 3_000,
    }).trim()
  } catch {
    return ''
  }
}

function readInitEnvCredentials(home) {
  const initPath = join(home, '.config', 'langfuse', 'init.env')
  if (!existsSync(initPath)) return null
  const map = {}
  for (const line of readFileSync(initPath, 'utf8').split('\n')) {
    if (!line || line.startsWith('#') || !line.includes('=')) continue
    const eq = line.indexOf('=')
    const k = line.slice(0, eq).trim()
    const v = line.slice(eq + 1).trim().replace(/^['"]|['"]$/g, '')
    map[k] = v
  }
  const pub = map.LANGFUSE_INIT_PROJECT_PUBLIC_KEY || ''
  const sec = map.LANGFUSE_INIT_PROJECT_SECRET_KEY || ''
  return pub && sec ? { publicKey: pub, secretKey: sec } : null
}

export function resolveLangfuseAuth(home = homedir()) {
  const host = (process.env.LANGFUSE_BASE_URL || process.env.LANGFUSE_HOST || LANGFUSE_HOST_DEFAULT)
    .trim()
    .replace(/\/+$/, '')
  const directPub = (process.env.LANGFUSE_PUBLIC_KEY || '').trim()
  const directSec = (process.env.LANGFUSE_SECRET_KEY || '').trim()
  if (directPub && directSec) {
    return {
      host,
      authHeader: `Basic ${Buffer.from(`${directPub}:${directSec}`, 'utf8').toString('base64')}`,
    }
  }
  const credPub = readSystemdCredIfPresent(home, 'langfuse-public-key')
  const credSec = readSystemdCredIfPresent(home, 'langfuse-secret-key')
  if (credPub && credSec) {
    return {
      host,
      authHeader: `Basic ${Buffer.from(`${credPub}:${credSec}`, 'utf8').toString('base64')}`,
    }
  }
  const fromInit = readInitEnvCredentials(home)
  if (fromInit) {
    return {
      host,
      authHeader: `Basic ${Buffer.from(`${fromInit.publicKey}:${fromInit.secretKey}`, 'utf8').toString('base64')}`,
    }
  }
  return null
}

function makeOtlpStringAttr(key, value) {
  return {
    key,
    value: { stringValue: typeof value === 'string' ? value : JSON.stringify(value) },
  }
}

export function buildGuardrailOtlpSpan(spec) {
  const startNano = BigInt(Math.max(1, Math.trunc(spec.startMs))) * 1_000_000n
  const durNano = BigInt(Math.max(0, Math.round((spec.durationMs || 0) * 1_000_000)))
  const endNano = startNano + durNano
  const tags = Array.isArray(spec.tags) ? spec.tags : []
  const attrs = [
    makeOtlpStringAttr('langfuse.observation.type', spec.observationType || 'span'),
    makeOtlpStringAttr('langfuse.trace.name', spec.traceName),
    makeOtlpStringAttr('langfuse.session.id', spec.sessionId),
    makeOtlpStringAttr('langfuse.environment', spec.environment || GUARDRAIL_ENVIRONMENT),
    makeOtlpStringAttr('langfuse.observation.level', spec.level || 'DEFAULT'),
    {
      key: 'langfuse.trace.tags',
      value: { arrayValue: { values: tags.map((t) => ({ stringValue: String(t) })) } },
    },
  ]
  const meta = spec.metadata && typeof spec.metadata === 'object' ? spec.metadata : {}
  for (const [k, v] of Object.entries(meta)) {
    attrs.push(makeOtlpStringAttr(`langfuse.observation.metadata.${k}`, JSON.stringify(v)))
  }
  return {
    traceId: spec.traceId,
    spanId: spec.spanId,
    name: spec.spanName,
    kind: 1,
    startTimeUnixNano: startNano.toString(),
    endTimeUnixNano: endNano.toString(),
    status: { code: spec.failed ? 2 : 1 },
    attributes: attrs,
  }
}

export async function langfuseApiJson(auth, method, path, body) {
  const res = await fetch(`${auth.host}${path}`, {
    method,
    headers: {
      authorization: auth.authHeader,
      'content-type': 'application/json',
      'x-langfuse-ingestion-version': '4',
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    signal: AbortSignal.timeout(HTTP_TIMEOUT_MS_MAX),
  })
  const text = await res.text()
  let parsed = null
  try {
    parsed = text ? JSON.parse(text) : null
  } catch {
    parsed = null
  }
  return { ok: res.ok, status: res.status, text, json: parsed }
}

export async function sendOtlpBatch(auth, spans, serviceName = 'cats-guardrails') {
  if (spans.length === 0) return { accepted: 0 }
  assertInternalInvariant(spans.length <= OTLP_BATCH_SPANS_MAX, 'Batch exceeds OTLP_BATCH_SPANS_MAX')
  const payload = {
    resourceSpans: [
      {
        resource: {
          attributes: [
            makeOtlpStringAttr('service.name', serviceName),
            makeOtlpStringAttr('deployment.environment', GUARDRAIL_ENVIRONMENT),
          ],
        },
        scopeSpans: [
          {
            scope: { name: 'cats.guardrails.v1', version: '1.0.0' },
            spans,
          },
        ],
      },
    ],
  }
  const res = await langfuseApiJson(auth, 'POST', '/api/public/otel/v1/traces', payload)
  if (!res.ok) {
    throw new Error(`Langfuse OTLP HTTP ${res.status}: ${res.text.slice(0, 200)}`)
  }
  const rejected = Number(res.json?.partialSuccess?.rejectedSpans || 0)
  if (rejected > 0 || res.json?.partialSuccess?.errorMessage) {
    throw new Error(`Langfuse OTLP partial rejection: ${JSON.stringify(res.json?.partialSuccess)}`)
  }
  return { accepted: spans.length }
}

function makeEnvFilter(envValue = GUARDRAIL_ENVIRONMENT) {
  return { column: 'environment', operator: '=', value: envValue, type: 'string' }
}

function buildTopAndSeriesWidgets() {
  const env = makeEnvFilter()
  return [
    {
      slot: { x: 0, y: 0, width: 3, height: 4 },
      body: {
        name: 'Post-cutover slipped violations',
        description: 'Executed footgun violations after global hooks went live (2026-11-22T09:26Z). Target = 0.',
        view: 'observations',
        dimensions: [],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'all of', value: ['guardrail:slipped-violation', 'cohort:post-cutover'], type: 'arrayOptions' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
    {
      slot: { x: 3, y: 0, width: 3, height: 4 },
      body: {
        name: 'Pre-cutover 72h baseline violations',
        description: 'Executed footgun violations in the 72h prose-only baseline before cutover across all 7 categories.',
        view: 'observations',
        dimensions: [],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'all of', value: ['guardrail:slipped-violation', 'cohort:pre-cutover'], type: 'arrayOptions' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
    {
      slot: { x: 6, y: 0, width: 3, height: 4 },
      body: {
        name: 'Live guardrail interceptions',
        description: 'Forbidden writes, patches, deploys, test suites, commits, pushes, and hanging subprocesses blocked or rewritten by G1-G7.',
        view: 'observations',
        dimensions: [],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:interception'], type: 'arrayOptions' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
    {
      slot: { x: 9, y: 0, width: 3, height: 4 },
      body: {
        name: 'Guardrail hook latency p95',
        description: '95th-percentile execution latency across live cats-guardrail.mjs evaluations.',
        view: 'observations',
        dimensions: [],
        metrics: [{ measure: 'latency', agg: 'p95' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:hook-eval'], type: 'arrayOptions' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
    {
      slot: { x: 0, y: 4, width: 6, height: 6 },
      body: {
        name: 'Executed footgun violations over time (before vs after)',
        description: 'Hourly/daily executed violations by category (G1 host UI, G2 local main, G3 raw deploy, G4 banned test, G6 hung stall, port/worktree collisions). Drops to 0 at cutover.',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:slipped-violation'], type: 'arrayOptions' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
    {
      slot: { x: 6, y: 4, width: 6, height: 6 },
      body: {
        name: 'Guardrail interceptions over time by rule (G1-G7)',
        description: 'Live deterministic blocks and < /dev/null rewrites caught at PreToolUse / Git hook boundaries.',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:interception'], type: 'arrayOptions' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
    {
      slot: { x: 0, y: 10, width: 6, height: 6 },
      body: {
        name: 'Wasted thrash, hung stalls & collisions over time (ms)',
        description: 'Wall-clock milliseconds burned in mock/unit/E2E thrash, >=5m hung runner/socket stalls, and port/worktree collisions (68.22h pre-cutover -> 0 post-cutover).',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'latency', agg: 'sum' }],
        filters: [env, { column: 'tags', operator: 'all of', value: ['guardrail:activity-span', 'activity:waste'], type: 'arrayOptions' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
    {
      slot: { x: 6, y: 10, width: 6, height: 6 },
      body: {
        name: 'Productive, seeded DST & live MCP/WebMCP time (ms)',
        description: 'Wall-clock milliseconds spent in seeded DST simulations, live Monad/Portal MCP & WebMCP primitives, and productive code/build work.',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'latency', agg: 'sum' }],
        filters: [env, { column: 'tags', operator: 'all of', value: ['guardrail:activity-span', 'activity:healthy'], type: 'arrayOptions' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
  ]
}

function buildBreakdownAndScoreWidgets() {
  const env = makeEnvFilter()
  const scoreEnv = { column: 'environment', operator: 'any of', value: ['default', GUARDRAIL_ENVIRONMENT], type: 'stringOptions' }
  return [
    {
      slot: { x: 0, y: 16, width: 6, height: 6 },
      body: {
        name: 'Human frustration & re-do correction turns over time',
        description: 'User prompts correcting ignored rules, hardcoded UI, clobbered deploys, or re-doing work across harnesses.',
        view: 'observations',
        dimensions: [{ field: 'traceName' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:human-correction'], type: 'arrayOptions' }],
        chartType: 'BAR_TIME_SERIES',
        chartConfig: { type: 'BAR_TIME_SERIES' },
      },
    },
    {
      slot: { x: 6, y: 16, width: 6, height: 6 },
      body: {
        name: 'All live hook evaluations by rule / gate',
        description: 'Full distribution of live cats-guardrail.mjs evaluations (allow, auto_allow, rewrite, deny, stop-check).',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:hook-eval'], type: 'arrayOptions' }],
        chartType: 'HORIZONTAL_BAR',
        chartConfig: { type: 'HORIZONTAL_BAR' },
      },
    },
    {
      slot: { x: 0, y: 22, width: 6, height: 6 },
      body: {
        name: 'Interceptions by rule (G1-G7)',
        description: 'Which deterministic rules agents attempt to violate most frequently.',
        view: 'observations',
        dimensions: [{ field: 'name' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'any of', value: ['guardrail:interception'], type: 'arrayOptions' }],
        chartType: 'HORIZONTAL_BAR',
        chartConfig: { type: 'HORIZONTAL_BAR' },
      },
    },
    {
      slot: { x: 6, y: 22, width: 6, height: 6 },
      body: {
        name: 'Executed baseline violations by harness',
        description: 'Historical 72h executed footgun violations broken down by coding harness (antigravity, codex, claude).',
        view: 'observations',
        dimensions: [{ field: 'traceName' }],
        metrics: [{ measure: 'count', agg: 'count' }],
        filters: [env, { column: 'tags', operator: 'all of', value: ['guardrail:slipped-violation', 'cohort:pre-cutover'], type: 'arrayOptions' }],
        chartType: 'HORIZONTAL_BAR',
        chartConfig: { type: 'HORIZONTAL_BAR' },
      },
    },
    {
      slot: { x: 0, y: 28, width: 6, height: 6 },
      body: {
        name: 'Monad compiled host UI LOC (ratchet toward minimal shell)',
        description: 'Total lines of compiled React/CSS in Monad non-API routes + canvas/design-system components (peaked at 7,648 LOC -> ratcheting down as Projections replace hardcoded host UI).',
        view: 'scores-numeric',
        dimensions: [],
        metrics: [{ measure: 'value', agg: 'avg' }],
        filters: [scoreEnv, { column: 'name', operator: '=', value: 'monad_compiled_host_ui_loc', type: 'string' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
    {
      slot: { x: 6, y: 28, width: 6, height: 6 },
      body: {
        name: 'Rolling 72h Git deletion churn % (re-do indicator)',
        description: 'Lines deleted / lines added percentage across herding-cats commits (43.4% during 72h re-do thrash; lower indicates clean forward progress).',
        view: 'scores-numeric',
        dimensions: [],
        metrics: [{ measure: 'value', agg: 'avg' }],
        filters: [scoreEnv, { column: 'name', operator: '=', value: 'git_72h_deletion_churn_pct', type: 'string' }],
        chartType: 'LINE_TIME_SERIES',
        chartConfig: { type: 'LINE_TIME_SERIES' },
      },
    },
    {
      slot: { x: 0, y: 34, width: 6, height: 4 },
      body: {
        name: 'Frozen legacy Monad host UI file ceiling',
        description: 'Count of files remaining in APPROVED_LEGACY_HOST_UI_FILES (ratcheted 24 -> 18 after DesignSystemStudio migration).',
        view: 'scores-numeric',
        dimensions: [],
        metrics: [{ measure: 'value', agg: 'min' }],
        filters: [scoreEnv, { column: 'name', operator: '=', value: 'monad_approved_host_ui_files', type: 'string' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
    {
      slot: { x: 6, y: 34, width: 6, height: 4 },
      body: {
        name: 'Automated guardrail + hygiene + dataset checks passing',
        description: 'Latest passing count across 9 DST mutation canaries + 7 CI hygiene canaries + 10 Langfuse dataset replay cases (26 total).',
        view: 'scores-numeric',
        dimensions: [],
        metrics: [{ measure: 'value', agg: 'max' }],
        filters: [scoreEnv, { column: 'name', operator: '=', value: 'guardrail_automated_checks_passed', type: 'string' }],
        chartType: 'NUMBER',
        chartConfig: { type: 'NUMBER' },
      },
    },
  ]
}

export function buildGuardrailDashboardWidgetsSpec() {
  return [...buildTopAndSeriesWidgets(), ...buildBreakdownAndScoreWidgets()]
}
