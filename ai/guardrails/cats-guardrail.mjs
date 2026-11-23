#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process'
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  GuardrailLimitError,
  PIPE_BUF_BYTES,
  SESSION_DEDUP_ENTRIES_MAX,
  STDIN_BYTES_MAX,
  TARGET_PATHS_MAX,
  assertInternalInvariant,
  evaluateGuardrailEvent,
  extractApplyPatchTargets,
} from './guardrail-core.mjs'

const SNIP_HOOK_GUARD = '/home/carlos/.dotfiles/ai/snip/hook-guard.py'

function parseCliFlags(argv) {
  const out = {}
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]
    if (!arg.startsWith('--')) continue
    const key = arg.slice(2)
    const next = argv[i + 1]
    if (next !== undefined && !next.startsWith('--')) {
      out[key] = next
      i += 1
    } else {
      out[key] = 'true'
    }
  }
  return out
}

function readStdinBounded() {
  try {
    const buf = readFileSync(0)
    if (buf.byteLength > STDIN_BYTES_MAX) {
      throw new GuardrailLimitError('STDIN_BYTES_MAX', buf.byteLength, STDIN_BYTES_MAX)
    }
    return buf
  } catch (err) {
    if (err instanceof GuardrailLimitError) throw err
    return Buffer.alloc(0)
  }
}

function sanitizeSessionId(rawId) {
  const cleaned = String(rawId || 'default').replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 96)
  return cleaned || 'default'
}

function loadSessionState(stateDir, sessionId) {
  const filePath = join(stateDir, 'sessions', `${sanitizeSessionId(sessionId)}.json`)
  if (!existsSync(filePath)) {
    return { uiLock: false, allowHostUi: false, blockedStopSha: '', recentKeys: [] }
  }
  try {
    const parsed = JSON.parse(readFileSync(filePath, 'utf8'))
    return {
      uiLock: Boolean(parsed?.uiLock),
      allowHostUi: Boolean(parsed?.allowHostUi),
      blockedStopSha: typeof parsed?.blockedStopSha === 'string' ? parsed.blockedStopSha : '',
      recentKeys: Array.isArray(parsed?.recentKeys) ? parsed.recentKeys.slice(-SESSION_DEDUP_ENTRIES_MAX) : [],
    }
  } catch {
    return { uiLock: false, allowHostUi: false, blockedStopSha: '', recentKeys: [] }
  }
}

function saveSessionState(stateDir, sessionId, state) {
  const sessionsDir = join(stateDir, 'sessions')
  mkdirSync(sessionsDir, { recursive: true })
  const filePath = join(sessionsDir, `${sanitizeSessionId(sessionId)}.json`)
  const bounded = {
    uiLock: Boolean(state.uiLock),
    allowHostUi: Boolean(state.allowHostUi),
    blockedStopSha: String(state.blockedStopSha || ''),
    recentKeys: (state.recentKeys || []).slice(-SESSION_DEDUP_ENTRIES_MAX),
  }
  writeFileSync(filePath, JSON.stringify(bounded), 'utf8')
}

function appendAuditReceipt(stateDir, entry) {
  mkdirSync(stateDir, { recursive: true })
  const compact = {
    ts: entry.ts,
    iso: entry.iso,
    harness: entry.harness,
    sessionId: String(entry.sessionId || '').slice(0, 96),
    event: entry.event,
    tool: String(entry.tool || '').slice(0, 64),
    action: entry.action,
    ruleId: entry.ruleId,
    target: String(entry.target || '').slice(0, 240),
    reason: String(entry.reason || '').slice(0, 320),
    latencyMs: entry.latencyMs,
  }
  const line = `${JSON.stringify(compact)}\n`
  const byteLen = Buffer.byteLength(line, 'utf8')
  assertInternalInvariant(byteLen <= PIPE_BUF_BYTES, `Audit receipt exceeded PIPE_BUF (${byteLen})`)
  appendFileSync(join(stateDir, 'events.jsonl'), line, 'utf8')
  const isInterception =
    entry.action === 'deny' || entry.action === 'rewrite' || entry.action === 'block_stop'
  if (isInterception && process.env.CATS_SKIP_LANGFUSE !== '1') {
    const syncScript = fileURLToPath(new URL('./guardrail-langfuse.mjs', import.meta.url))
    if (existsSync(syncScript)) {
      try {
        const child = spawn(process.execPath, [syncScript, '--sync-receipts-only'], {
          detached: true,
          stdio: 'ignore',
          env: { ...process.env, CATS_GUARDRAILS_STATE_DIR: stateDir },
        })
        child.unref()
      } catch {
      }
    }
  }
}

function inspectWorktreeAheadSignature(cwd) {
  const dir = resolve(cwd || process.cwd())
  if (!existsSync(join(dir, '.git')) || existsSync(join(dir, '.jj'))) {
    return { headSha: '', hasUnverifiedAheadCommit: false }
  }
  const ahead = spawnSync('git', ['-C', dir, 'rev-list', '--count', 'origin/main..HEAD'], {
    encoding: 'utf8',
    timeout: 1_500,
  })
  const count = ahead.status === 0 ? Number.parseInt(ahead.stdout.trim(), 10) : 0
  if (!Number.isFinite(count) || count <= 0) {
    return { headSha: '', hasUnverifiedAheadCommit: false }
  }
  const shaRes = spawnSync('git', ['-C', dir, 'rev-parse', 'HEAD'], {
    encoding: 'utf8',
    timeout: 1_500,
  })
  const headSha = shaRes.status === 0 ? shaRes.stdout.trim() : ''
  const verifyRes = spawnSync('git', ['-C', dir, 'verify-commit', 'HEAD'], {
    encoding: 'utf8',
    timeout: 2_000,
  })
  return { headSha, hasUnverifiedAheadCommit: verifyRes.status !== 0 }
}

function extractAntigravityToolTargets(toolName, args) {
  const a = args && typeof args === 'object' ? args : {}
  if (toolName === 'write_file') {
    return [{ path: String(a.Path || ''), content: String(a.Content || '') }]
  }
  if (toolName === 'edit_file' || toolName === 'replace_file_content') {
    return [{ path: String(a.Path || a.TargetFile || ''), content: String(a.Replacement || a.ReplacementContent || '') }]
  }
  if (toolName === 'multi_replace_file_content') {
    const chunks = Array.isArray(a.ReplacementChunks)
      ? a.ReplacementChunks.map((c) => String(c?.ReplacementContent || '')).join('\n')
      : ''
    return [{ path: String(a.TargetFile || a.Path || ''), content: chunks }]
  }
  return []
}

function extractStandardToolTargets(toolName, input) {
  const inp = input && typeof input === 'object' ? input : {}
  if (toolName === 'Write' || toolName === 'write') {
    return [{ path: String(inp.file_path || inp.path || ''), content: String(inp.content || '') }]
  }
  if (toolName === 'Edit' || toolName === 'edit') {
    return [{ path: String(inp.file_path || inp.path || ''), content: String(inp.new_string || inp.replacement || '') }]
  }
  if (toolName === 'MultiEdit') {
    const edits = Array.isArray(inp.edits) ? inp.edits.map((e) => String(e?.new_string || '')).join('\n') : ''
    return [{ path: String(inp.file_path || ''), content: edits }]
  }
  if (toolName === 'NotebookEdit') {
    return [{ path: String(inp.notebook_path || ''), content: String(inp.new_source || '') }]
  }
  if (toolName === 'apply_patch') {
    const patchStr =
      typeof input === 'string'
        ? input
        : String(inp.patch || inp.input || inp.diff || inp.command || '')
    return extractApplyPatchTargets(patchStr)
  }
  return []
}

function buildHarnessContext(harness, cliEvent, payload, sessionState) {
  const envAllow = process.env.MONAD_ALLOW_HOST_UI === '1'
  const ghActions = process.env.GITHUB_ACTIONS === 'true'

  if (harness === 'antigravity') {
    const event =
      cliEvent ||
      (payload.toolCall ? 'PreToolUse' : payload.terminationReason ? 'Stop' : 'PreInvocation')
    const ws = Array.isArray(payload.workspacePaths) && payload.workspacePaths[0]
      ? String(payload.workspacePaths[0])
      : process.cwd()
    const toolName = String(payload.toolCall?.name || '')
    const args = payload.toolCall?.args || {}
    const targets = extractAntigravityToolTargets(toolName, args)
    const commandLine = toolName === 'run_command' ? String(args.CommandLine || '') : ''
    const stopCheck = event === 'Stop' ? inspectWorktreeAheadSignature(ws) : { headSha: '', hasUnverifiedAheadCommit: false }
    return {
      harness,
      event,
      sessionId: String(payload.conversationId || 'antigravity'),
      dedupKey: `${event}:${payload.stepIdx ?? payload.invocationNum ?? payload.executionNum ?? ''}:${toolName}:${commandLine.slice(0, 80)}:${targets[0]?.path || ''}`,
      cwd: ws,
      userPrompt: String(payload.lastUserInput || ''),
      sessionUiLock: sessionState.uiLock,
      sessionAllowHostUi: sessionState.allowHostUi,
      allowHostUiEnv: envAllow,
      githubActionsEnv: ghActions,
      toolName,
      targets,
      commandLine,
      isDaemon: Boolean(args.IsDaemon),
      terminationReason: String(payload.terminationReason || ''),
      stopHookActive: false,
      alreadyBlockedCommit: sessionState.blockedStopSha,
      headSha: stopCheck.headSha,
      hasUnverifiedAheadCommit: stopCheck.hasUnverifiedAheadCommit,
    }
  }

  const event = cliEvent || String(payload.hook_event_name || 'PreToolUse')
  const cwd = String(payload.cwd || process.cwd())
  const toolName = String(payload.tool_name || '')
  const toolInput = payload.tool_input ?? {}
  const targets = extractStandardToolTargets(toolName, toolInput)
  let commandLine = ''
  if (toolName === 'Bash' || toolName === 'shell' || toolName === 'exec_command') {
    commandLine = Array.isArray(toolInput?.cmd)
      ? toolInput.cmd.join(' ')
      : String(toolInput?.command || toolInput?.cmd || '')
  } else if (toolName === 'apply_patch' && targets.length === 0 && typeof toolInput?.command === 'string') {
    commandLine = toolInput.command
  }
  const stopCheck =
    event === 'Stop' && !payload.stop_hook_active
      ? inspectWorktreeAheadSignature(cwd)
      : { headSha: '', hasUnverifiedAheadCommit: false }
  return {
    harness,
    event,
    sessionId: String(payload.session_id || harness),
    dedupKey: `${event}:${payload.tool_use_id || ''}:${toolName}:${commandLine.slice(0, 80)}:${targets[0]?.path || ''}`,
    cwd,
    userPrompt: String(payload.prompt || ''),
    sessionUiLock: sessionState.uiLock,
    sessionAllowHostUi: sessionState.allowHostUi,
    allowHostUiEnv: envAllow,
    githubActionsEnv: ghActions,
    toolName,
    targets,
    commandLine,
    isDaemon: Boolean(toolInput?.run_in_background),
    stopHookActive: Boolean(payload.stop_hook_active),
    alreadyBlockedCommit: sessionState.blockedStopSha,
    headSha: stopCheck.headSha,
    hasUnverifiedAheadCommit: stopCheck.hasUnverifiedAheadCommit,
  }
}

function buildGitHookContext(gitHook, flags, stdinText) {
  const envAllow = process.env.MONAD_ALLOW_HOST_UI === '1'
  const topRes = spawnSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8', timeout: 2_000 })
  const gitTopLevel = topRes.status === 0 ? topRes.stdout.trim() : process.cwd()

  if (gitHook === 'pre-commit') {
    const diffRes = spawnSync(
      'git',
      ['-C', gitTopLevel, 'diff', '--cached', '--name-only', '--diff-filter=ACM', '-z'],
      { encoding: 'utf8', maxBuffer: STDIN_BYTES_MAX, timeout: 3_000 },
    )
    const names = diffRes.status === 0 ? diffRes.stdout.split('\0').filter(Boolean).slice(0, TARGET_PATHS_MAX) : []
    const targets = []
    for (const rel of names) {
      let content = ''
      if (/\.(?:[cm]?[jt]sx?|jsonc|css)$/.test(rel)) {
        const blob = spawnSync('git', ['-C', gitTopLevel, 'show', `:${rel}`], {
          encoding: 'utf8',
          maxBuffer: STDIN_BYTES_MAX,
          timeout: 2_000,
        })
        if (blob.status === 0) content = blob.stdout
      }
      targets.push({ path: rel, content })
    }
    return {
      harness: 'git',
      event: 'pre-commit',
      gitHook: 'pre-commit',
      sessionId: 'git-pre-commit',
      dedupKey: '',
      cwd: gitTopLevel,
      gitTopLevel,
      allowHostUiEnv: envAllow,
      githubActionsEnv: process.env.GITHUB_ACTIONS === 'true',
      toolName: 'git-commit',
      targets,
    }
  }

  const pushRefs = stdinText
    .split('\n')
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split(/\s+/)
      return { localRef: parts[0] || '', localSha: parts[1] || '', remoteRef: parts[2] || '', remoteSha: parts[3] || '' }
    })
  return {
    harness: 'git',
    event: 'pre-push',
    gitHook: 'pre-push',
    sessionId: 'git-pre-push',
    dedupKey: '',
    cwd: gitTopLevel,
    gitTopLevel,
    remoteUrl: String(flags['remote-url'] || ''),
    pushRefs,
    allowHostUiEnv: envAllow,
    githubActionsEnv: process.env.GITHUB_ACTIONS === 'true',
    toolName: 'git-push',
    targets: [],
  }
}

function emitHarnessResponseAndExit(harness, ctx, rawPayload, rawStdinBuf, result) {
  if (harness === 'git') {
    if (result.action === 'deny') {
      process.stderr.write(`${result.reason}\n`)
      process.exit(1)
    }
    process.exit(0)
  }

  if (harness === 'antigravity') {
    if (ctx.event === 'PreInvocation' || ctx.event === 'SessionStart') {
      process.stdout.write('{}\n')
      process.exit(0)
    }
    if (ctx.event === 'Stop') {
      const out =
        result.action === 'block_stop'
          ? { decision: 'continue', reason: result.reason }
          : { decision: 'stop' }
      process.stdout.write(`${JSON.stringify(out)}\n`)
      process.exit(0)
    }
    if (result.action === 'deny') {
      process.stdout.write(`${JSON.stringify({ decision: 'deny', reason: result.reason })}\n`)
      process.exit(0)
    }
    if (result.action === 'rewrite') {
      process.stdout.write(
        `${JSON.stringify({
          decision: 'allow',
          reason: result.reason,
          overwrite: { CommandLine: result.rewrittenCommand },
        })}\n`,
      )
      process.exit(0)
    }
    if (result.action === 'auto_allow') {
      process.stdout.write(
        `${JSON.stringify({
          decision: 'allow',
          permissionOverrides: ['command(git push)'],
        })}\n`,
      )
      process.exit(0)
    }
    if (result.action === 'ask_first') {
      process.stdout.write(`${JSON.stringify({ decision: 'ask', reason: result.reason })}\n`)
      process.exit(0)
    }
    process.stdout.write(`${JSON.stringify({ decision: 'allow' })}\n`)
    process.exit(0)
  }

  if (harness === 'claude') {
    if (ctx.event === 'Stop') {
      if (result.action === 'block_stop') {
        process.stdout.write(`${JSON.stringify({ decision: 'block', reason: result.reason })}\n`)
      }
      process.exit(0)
    }
    if (ctx.event !== 'PreToolUse') {
      process.exit(0)
    }
    if (result.action === 'deny') {
      process.stderr.write(`${result.reason}\n`)
      process.exit(2)
    }
    if (result.action === 'rewrite') {
      const origInput = rawPayload?.tool_input && typeof rawPayload.tool_input === 'object' ? rawPayload.tool_input : {}
      process.stdout.write(
        `${JSON.stringify({
          hookSpecificOutput: {
            hookEventName: 'PreToolUse',
            permissionDecision: 'allow',
            permissionDecisionReason: result.reason,
            updatedInput: { ...origInput, command: result.rewrittenCommand },
          },
        })}\n`,
      )
      process.exit(0)
    }
    if (result.action === 'auto_allow') {
      process.stdout.write(
        `${JSON.stringify({
          hookSpecificOutput: {
            hookEventName: 'PreToolUse',
            permissionDecision: 'allow',
            permissionDecisionReason: result.reason,
          },
        })}\n`,
      )
      process.exit(0)
    }
    if (ctx.toolName === 'Bash' && process.env.CATS_SKIP_SNIP !== '1' && existsSync(SNIP_HOOK_GUARD)) {
      const snip = spawnSync('/usr/bin/python3', ['-I', SNIP_HOOK_GUARD], {
        input: rawStdinBuf,
        maxBuffer: STDIN_BYTES_MAX,
        timeout: 2_000,
      })
      if (snip.stdout && snip.stdout.byteLength > 0) {
        process.stdout.write(snip.stdout)
      }
    }
    process.exit(0)
  }

  if (ctx.event === 'Stop' && result.action === 'block_stop') {
    process.stdout.write(`${JSON.stringify({ decision: 'block', reason: result.reason })}\n`)
    process.exit(0)
  }
  if (result.action === 'deny') {
    process.stderr.write(`${result.reason}\n`)
    process.exit(2)
  }
  process.exit(0)
}

function main() {
  const t0 = performance.now()
  const flags = parseCliFlags(process.argv.slice(2))
  const stateDir =
    flags['state-dir'] ||
    process.env.CATS_GUARDRAILS_STATE_DIR ||
    join(homedir(), '.local', 'state', 'cats-guardrails')
  const rawStdinBuf = readStdinBounded()
  const stdinText = rawStdinBuf.toString('utf8')

  if (flags['git-hook']) {
    const ctx = buildGitHookContext(flags['git-hook'], flags, stdinText)
    const result = evaluateGuardrailEvent(ctx)
    const latencyMs = Math.round((performance.now() - t0) * 100) / 100
    appendAuditReceipt(stateDir, {
      ts: Date.now(),
      iso: new Date().toISOString(),
      harness: 'git',
      sessionId: ctx.sessionId,
      event: ctx.event,
      tool: ctx.toolName,
      action: result.action,
      ruleId: result.ruleId,
      target: ctx.targets?.[0]?.path || ctx.remoteUrl || ctx.gitTopLevel,
      reason: result.reason,
      latencyMs,
    })
    emitHarnessResponseAndExit('git', ctx, {}, rawStdinBuf, result)
    return
  }

  const harness = String(flags.harness || 'claude').toLowerCase()
  let payload = {}
  if (stdinText.trim()) {
    try {
      payload = JSON.parse(stdinText)
    } catch {
      payload = {}
    }
  }
  const sessionId = String(payload.conversationId || payload.session_id || harness)
  const sessionState = loadSessionState(stateDir, sessionId)
  const ctx = buildHarnessContext(harness, flags.event, payload, sessionState)
  const result = evaluateGuardrailEvent(ctx)
  const latencyMs = Math.round((performance.now() - t0) * 100) / 100

  const isDuplicate = Boolean(ctx.dedupKey && sessionState.recentKeys.includes(ctx.dedupKey))
  const nextKeys =
    ctx.dedupKey && !isDuplicate
      ? [...sessionState.recentKeys, ctx.dedupKey]
      : sessionState.recentKeys
  saveSessionState(stateDir, sessionId, {
    uiLock: result.sessionModePatch.uiLock,
    allowHostUi: result.sessionModePatch.allowHostUi,
    blockedStopSha: result.action === 'block_stop' ? ctx.headSha : sessionState.blockedStopSha,
    recentKeys: nextKeys,
  })

  if (!isDuplicate) {
    appendAuditReceipt(stateDir, {
      ts: Date.now(),
      iso: new Date().toISOString(),
      harness,
      sessionId,
      event: ctx.event,
      tool: ctx.toolName || ctx.event,
      action: result.action,
      ruleId: result.ruleId,
      target: ctx.targets?.[0]?.path || ctx.commandLine || ctx.cwd,
      reason: result.reason,
      latencyMs,
    })
  }
  emitHarnessResponseAndExit(harness, ctx, payload, rawStdinBuf, result)
}

main()
