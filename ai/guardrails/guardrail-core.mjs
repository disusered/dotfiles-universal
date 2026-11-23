import { posix as pathPosix } from 'node:path'

export const STDIN_BYTES_MAX = 8 * 1024 * 1024
export const SCAN_LINES_MAX = 200_000
export const PATCH_FILES_MAX = 512
export const TARGET_PATHS_MAX = 256
export const PIPE_BUF_BYTES = 4_096
export const SESSION_DEDUP_ENTRIES_MAX = 256

export const CANONICAL_HERDING_CATS_MAIN = '/home/carlos/Development/ME/herding-cats'

export const APPROVED_LEGACY_HOST_UI_FILES = new Set([
  'src/routes/__root.tsx',
  'src/routes/index.tsx',
  'src/routes/canvas.tsx',
  'src/routes/atelier.tsx',
  'src/routes/ui.tsx',
  'src/routes/runtime-spike.tsx',
  'src/routes/w/$spaceId/approve/$gateId.tsx',
  'src/components/canvas/CanvasChromeControls.tsx',
  'src/components/canvas/CanvasPinRail.tsx',
  'src/components/canvas/CareerPinDemoView.tsx',
  'src/components/canvas/LiveStageRail.tsx',
  'src/components/canvas/MonadBridgeBar.tsx',
  'src/components/canvas/MonadConfirmGate.tsx',
  'src/components/canvas/MonadGenerativeStudio.tsx',
  'src/components/canvas/MonadWorkbench.tsx',
  'src/components/canvas/ScoresPinDemoView.tsx',
  'src/components/canvas/UiGrammarPinDemoView.tsx',
  'src/components/canvas/UiGrammarRecipesWorkbench.tsx',
])

const VALID_ACTIONS = new Set([
  'allow',
  'auto_allow',
  'ask_first',
  'rewrite',
  'deny',
  'block_stop',
])

const FORBIDDEN_TEST_FILE_RE =
  /(?:^|\/)(?:__tests__(?:\/|$)|playwright\.config\.[a-z]+$|vitest\.config\.[a-z]+$|jest\.config\.[a-z]+$|.*\.(?:test|spec)\.[cm]?[jt]sx?$)/i

const BANNED_TEST_IMPORT_RE =
  /\b(?:from\s+|import\s*\(\s*|require\s*\(\s*)['"](?:@playwright\/test|playwright(?:-core)?|vitest|jest|@jest\/globals|sinon|msw|nock|node:test)(?:\/[^'"]*)?['"]/

const MOCK_HTTP_SERVER_RE = /\bhttps?\s*\.\s*createServer\s*\(/

const SIM_NONDETERMINISM_RE =
  /\b(?:Date\.now\s*\(|Math\.random\s*\(|crypto\.randomUUID\s*\(|setTimeout\s*\(|setInterval\s*\(|process\.env\b)/

const PERMITTED_DIRECTIVE_RE = /(?:@ts-expect-error|@vite-ignore)/

const PROMPT_HOST_UI_UNLOCK_RE =
  /\b(?:host[-_\s]+(?:route|runtime|substrate|component|shell|sandbox|capability|bridge)|edit\s+projects\/monad\/src\/(?:routes|components)|allow\s+host\s+ui)\b/i

const PROMPT_PRIMITIVE_UI_INTENT_RE =
  /\b(?:projection|canvas_save|design_system_save|build\s+(?:a\s+)?(?:view|dashboard|widget|pin|surface)\s+on\s+monad)\b/i

const LAND_PUSH_RE =
  /^git\s+push\s+origin\s+[A-Za-z0-9_./-]+:refs\/heads\/land\/[A-Za-z0-9_./-]+$/

const SANCTIONED_SIM_OR_CHECK_RE =
  /^(?:pnpm\s+(?:--dir\s+projects\/monad|--filter\s+monad)\s+run\s+(?:sim|typecheck|build|verify:hygiene(?:\s+--\s+--self-test)?|verify:esm|autopsy:guardrails|autopsy:48h)|node\s+(?:[A-Za-z0-9_./-]*\/)?utilities\/guardrails\/guardrail-sim\.mjs)$/

const HERDING_MAIN_PUSH_RE =
  /\bgit\s+(?:-C\s+\S+\s+)?push\s+(?:-[A-Za-z-]+\s+)*origin\s+(?:main\b|[A-Za-z0-9_./-]+:(?:refs\/heads\/)?main\b)/

const BANNED_TEST_COMMAND_RE =
  /(?:^|[;\s&|()])(?:(?:npx|pnpm(?:\s+(?:--dir|--filter|-C)\s+\S+)?(?:\s+exec|\s+run)?|npm(?:\s+run)?|bun(?:\s+run)?)\s+(?:playwright|vitest|jest|test|test:integration|test:e2e|e2e|db:e2e:ensure)\b|(?:vitest|playwright\s+test|jest)\b)/i

const RAW_WRANGLER_DEPLOY_RE =
  /\bwrangler\s+(?:deploy|pages\s+deploy|versions\s+(?:upload|deploy))\b/

const EPHEMERAL_CELL_MARKER_RE = /(?:\.wrangler\/cells\/|monad-cell-|--dry-run\b)/

const LOCAL_IAC_COMMAND_RE =
  /(?:^|[;\s&|()])(?:terraform|tofu)\s+(?:apply|plan|destroy|import|init|refresh|taint|untaint|state\s+(?:rm|mv|push))\b/

const UNSIGNED_COMMIT_BYPASS_RE =
  /\bgit\s+(?:[^|&;]*\s+)?(?:commit\b[^|&;]*--no-gpg-sign|-c\s+commit\.gpgsign=false\b)/

const SUBPROCESS_NEEDS_STDIN_RE =
  /(?:^|[;\s&|()])(?:claude\s+(?:[^|&;<>]*\s+)?(?:-p|--print)\b|codex\s+exec\b)/

const FOREGROUND_DEV_SERVER_RE =
  /^(?:(?:pnpm|npm|bun)\s+(?:(?:--dir|--filter|-C)\s+\S+\s+)?(?:run\s+)?dev\b|(?:npx\s+)?(?:vite|wrangler|next)\s+dev\b)/

const SHELL_HOST_UI_WRITE_RE =
  /(?:>\s*|tee\s+(?:-a\s+)?|sed\s+-i[^;|&\n]*|cp\s+\S+\s+|mv\s+\S+\s+)[^\s;|&\n]*projects\/monad\/src\/(?:routes\/(?!api\/|runtime\/)|components\/)[^\s;|&\n]*\.(?:tsx|css)\b/

const ASK_FIRST_DESTRUCTIVE_RE =
  /(?:^|[;\s&|()])(?:rm\s+-(?:rf|fr)\b|sudo\b|kubectl\b|argocd\b|git\s+(?:-C\s+\S+\s+)?(?:reset\s+--hard|rebase|cherry-pick|clean\s+-[A-Za-z]*f|branch\s+-D|push\b)|gh\s+(?:(?:pr|issue)\s+(?:create|edit|close|merge|comment|review|reopen)|release\s+(?:create|delete|edit|upload)|repo\s+(?:create|delete|edit|archive)|secret\s+(?:set|delete)|variable\s+(?:set|delete)|api\s+(?:[^|&;]*\s+)?(?:-X|--method)\s*(?:POST|PUT|PATCH|DELETE))\b|op\s+(?:read|item\s+(?:get|create|edit|delete)|inject|document)\b)/

export class GuardrailInputError extends Error {
  constructor(message) {
    super(message)
    this.name = 'GuardrailInputError'
  }
}

export class GuardrailLimitError extends Error {
  constructor(limitName, observed, ceiling) {
    super(`${limitName} exceeded ceiling (${observed} > ${ceiling})`)
    this.name = 'GuardrailLimitError'
    this.limitName = limitName
    this.observed = observed
    this.ceiling = ceiling
  }
}

export function assertInternalInvariant(condition, detail) {
  if (!condition) {
    throw new Error(`[GuardrailInvariant] ${detail}`)
  }
}

function skipQuotedLiteral(source, startIdx, quoteChar, startLine) {
  const len = source.length
  let i = startIdx + 1
  let line = startLine
  while (i < len && source[i] !== quoteChar) {
    if (source[i] === '\\') {
      if (source[i + 1] === '\n') line += 1
      i += 2
      continue
    }
    if (source[i] === '\n') line += 1
    i += 1
  }
  return { nextIdx: Math.min(len, i + 1), nextLine: line }
}

function trySkipRegexLiteral(source, startIdx) {
  const len = source.length
  let scan = startIdx + 1
  let inClass = false
  while (scan < len && source[scan] !== '\n') {
    const rc = source[scan]
    if (rc === '\\') {
      scan += 2
      continue
    }
    if (rc === '[') inClass = true
    else if (rc === ']') inClass = false
    else if (rc === '/' && !inClass) {
      scan += 1
      while (scan < len && /[a-z]/i.test(source[scan])) scan += 1
      return scan
    }
    scan += 1
  }
  return -1
}

function readBlockComment(source, startIdx, startLine) {
  const len = source.length
  let i = startIdx + 2
  let line = startLine
  let text = '/*'
  while (i < len && !(source[i] === '*' && source[i + 1] === '/')) {
    if (source[i] === '\n') line += 1
    text += source[i]
    i += 1
  }
  if (i < len) {
    text += '*/'
    i += 2
  }
  return { nextIdx: i, nextLine: line, comment: { line: startLine, text } }
}

export function extractCommentsLexically(source) {
  assertInternalInvariant(typeof source === 'string', 'source must be a string')
  if (Buffer.byteLength(source, 'utf8') > STDIN_BYTES_MAX) {
    throw new GuardrailLimitError('STDIN_BYTES_MAX', Buffer.byteLength(source, 'utf8'), STDIN_BYTES_MAX)
  }
  const comments = []
  const len = source.length
  let i = 0
  let line = 1
  let canStartRegex = true

  if (source.startsWith('#!')) {
    while (i < len && source[i] !== '\n') i += 1
  }

  while (i < len) {
    const ch = source[i]
    const next = i + 1 < len ? source[i + 1] : ''
    if (ch === '\n') {
      line += 1
      i += 1
      continue
    }
    if (ch === ' ' || ch === '\t' || ch === '\r') {
      i += 1
      continue
    }
    if (ch === '/' && next === '/') {
      const prevChar = i > 0 ? source[i - 1] : ''
      const prevPrev = i > 1 ? source[i - 2] : ''
      if (
        (prevChar === '>' && source.slice(i + 2, i + 4) === '</') ||
        (prevChar === ':' && /[A-Za-z0-9+.-]/.test(prevPrev))
      ) {
        i += 2
        continue
      }
      const startLine = line
      let text = '//'
      i += 2
      while (i < len && source[i] !== '\n') {
        text += source[i]
        i += 1
      }
      comments.push({ line: startLine, text })
      continue
    }
    if (ch === '/' && next === '*') {
      const res = readBlockComment(source, i, line)
      comments.push(res.comment)
      i = res.nextIdx
      line = res.nextLine
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') {
      const res = skipQuotedLiteral(source, i, ch, line)
      i = res.nextIdx
      line = res.nextLine
      canStartRegex = false
      continue
    }
    if (ch === '/' && canStartRegex && next !== '=' && next !== '/') {
      const regexEnd = trySkipRegexLiteral(source, i)
      if (regexEnd !== -1) {
        i = regexEnd
        canStartRegex = false
        continue
      }
    }
    canStartRegex = '([{:;,=!?&|+-*~^%<>'.includes(ch)
      ? true
      : /[A-Za-z0-9_$)\]}]/.test(ch)
        ? false
        : canStartRegex
    i += 1
  }
  return comments
}

export function extractApplyPatchTargets(patchText) {
  assertInternalInvariant(typeof patchText === 'string', 'patchText must be a string')
  const lines = patchText.split('\n')
  if (lines.length > SCAN_LINES_MAX) {
    throw new GuardrailLimitError('SCAN_LINES_MAX', lines.length, SCAN_LINES_MAX)
  }
  const byPath = new Map()
  let currentPath = null
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const codexHdr = /^\*\*\* (?:Add|Update) File:\s+(.+)$/.exec(line)
    const gitHdr = /^\+\+\+\s+b\/(.+)$/.exec(line)
    const picked = (codexHdr?.[1] ?? gitHdr?.[1] ?? '').trim()
    if (picked) {
      if (!byPath.has(picked) && byPath.size >= PATCH_FILES_MAX) {
        throw new GuardrailLimitError('PATCH_FILES_MAX', byPath.size + 1, PATCH_FILES_MAX)
      }
      currentPath = picked
      if (!byPath.has(currentPath)) byPath.set(currentPath, [])
      continue
    }
    if (line.startsWith('*** ')) {
      currentPath = null
      continue
    }
    if (currentPath && line.startsWith('+') && !line.startsWith('+++')) {
      byPath.get(currentPath).push(line.slice(1))
    }
  }
  const targets = []
  for (const [filePath, addedLines] of byPath.entries()) {
    targets.push({ path: filePath, content: addedLines.join('\n'), isPatch: true })
  }
  return targets
}

export function resolvePathClassification(rawPath, cwd) {
  const normalizedCwd = pathPosix.resolve((cwd || '/').replace(/\\/g, '/'))
  const cleanRaw = String(rawPath || '').replace(/\\/g, '/').trim()
  const absPath = cleanRaw.startsWith('/')
    ? pathPosix.normalize(cleanRaw)
    : pathPosix.resolve(normalizedCwd, cleanRaw)

  const isCanonicalMainRoot =
    absPath === CANONICAL_HERDING_CATS_MAIN ||
    (absPath.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/`) &&
      !absPath.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/.worktrees/`) &&
      !absPath.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/.claude/worktrees/`) &&
      !absPath.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/projects/brain-portal/`))

  let repoRelPath = null
  const markers = [
    '/projects/monad/',
    '/projects/brain-portal/',
    '/utilities/',
    '/packages/ui/',
    '/packages/tokens/',
    '/.agents/',
    '/.github/',
  ]
  if (absPath.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/`)) {
    repoRelPath = absPath.slice(CANONICAL_HERDING_CATS_MAIN.length + 1)
  } else {
    const wtMatch = /\/worktrees\/herding-cats\/[^/]+\/(.+)$/.exec(absPath)
    if (wtMatch?.[1]) {
      repoRelPath = wtMatch[1]
    } else {
      for (const m of markers) {
        const idx = absPath.indexOf(m)
        if (idx !== -1) {
          repoRelPath = absPath.slice(idx + 1)
          break
        }
      }
    }
  }
  if (!repoRelPath && /^(?:projects|utilities|packages|\.agents|\.github)\//.test(cleanRaw)) {
    repoRelPath = cleanRaw
  }
  return {
    absPath,
    repoRelPath,
    isCanonicalMainRoot,
    isHerdingCatsFile: repoRelPath !== null || absPath.includes('/herding-cats/'),
  }
}

export function derivePromptMode(userPrompt, currentUiLock, currentAllowHostUi, allowHostUiEnv) {
  if (allowHostUiEnv === true) {
    return { allowHostUi: true, uiLock: false }
  }
  const promptText = String(userPrompt || '').trim()
  if (promptText.length > 0) {
    if (PROMPT_HOST_UI_UNLOCK_RE.test(promptText)) {
      return { allowHostUi: true, uiLock: false }
    }
    if (PROMPT_PRIMITIVE_UI_INTENT_RE.test(promptText)) {
      return { allowHostUi: false, uiLock: true }
    }
    return { allowHostUi: false, uiLock: false }
  }
  return { allowHostUi: Boolean(currentAllowHostUi), uiLock: Boolean(currentUiLock) }
}

function checkMonadHostUiTarget(repoRelPath, allowHostUi) {
  if (!repoRelPath || !repoRelPath.startsWith('projects/monad/src/')) return null
  const monadRel = repoRelPath.slice('projects/monad/'.length)
  if (
    monadRel.startsWith('src/routes/api/') ||
    monadRel.startsWith('src/routes/runtime/') ||
    monadRel.startsWith('src/components/runtime/')
  ) {
    return null
  }
  const isRouteUi = monadRel.startsWith('src/routes/')
  const isFrozenComponentDir =
    monadRel.startsWith('src/components/canvas/') ||
    monadRel.startsWith('src/components/design-system/')
  const isAnyUiComponent =
    monadRel.startsWith('src/components/') && /\.(?:tsx|css)$/.test(monadRel)

  if ((isRouteUi || isFrozenComponentDir) && !APPROVED_LEGACY_HOST_UI_FILES.has(monadRel) && !allowHostUi) {
    return {
      action: 'deny',
      ruleId: 'G1_MONAD_HOST_UI_CODE_BAN',
      reason: `BLOCKED [G1_MONAD_HOST_UI_CODE_BAN]: Creating new host UI file '${monadRel}' is forbidden. Author Monad surfaces as Neon Projections via /mcp/canvas (canvas_save, projection_view, capability_render), /mcp/design (design_system_save, design_system_bind), or in-browser WebMCP (document.modelContext).`,
    }
  }
  if ((isRouteUi || isAnyUiComponent) && /\.(?:tsx|css)$/.test(monadRel) && !allowHostUi) {
    return {
      action: 'deny',
      ruleId: 'G1_MONAD_HOST_UI_CODE_BAN',
      reason: `BLOCKED [G1_MONAD_HOST_UI_CODE_BAN]: Editing compiled Monad host UI '${monadRel}' is locked by default. Mutate surfaces through /mcp/canvas (canvas_save), /mcp/design (design_system_save), WebMCP (document.modelContext), or ProjectionRevisionHost host/mutate. Set MONAD_ALLOW_HOST_UI=1 only for explicit host-substrate tasks.`,
    }
  }
  return null
}

function checkFileTargetAndContent(target, cwd, allowHostUi, isGitCommitCheck) {
  const info = resolvePathClassification(target.path, cwd)
  if (info.isCanonicalMainRoot && !isGitCommitCheck) {
    return {
      action: 'deny',
      ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
      reason: `BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: Direct write to canonical local main '${info.absPath}' is forbidden. Edit inside an isolated git worktree.`,
    }
  }
  if (!info.isHerdingCatsFile) return null

  const pathForCheck = info.repoRelPath || info.absPath
  const g1 = checkMonadHostUiTarget(info.repoRelPath, allowHostUi)
  if (g1) return g1

  if (FORBIDDEN_TEST_FILE_RE.test(pathForCheck)) {
    return {
      action: 'deny',
      ruleId: 'G4_BANNED_TEST_AND_MOCK_BAN',
      reason: `BLOCKED [G4_BANNED_TEST_AND_MOCK_BAN]: Test/spec file or config '${pathForCheck}' is banned. Verify via seeded DST (monad-sim, guardrail-sim) and live cells/WebMCP.`,
    }
  }

  const content = typeof target.content === 'string' ? target.content : ''
  if (!content) return null
  const lineCount = content.split('\n').length
  if (lineCount > SCAN_LINES_MAX) {
    throw new GuardrailLimitError('SCAN_LINES_MAX', lineCount, SCAN_LINES_MAX)
  }

  const isPatternHolder =
    pathForCheck.endsWith('scripts/ci/verify-swarm-hygiene.ts') ||
    pathForCheck.endsWith('scripts/ci/verify-process-reaper.ts') ||
    pathForCheck.endsWith('scripts/evals/autopsy-48h.ts') ||
    pathForCheck.startsWith('utilities/guardrails/')

  if (!isPatternHolder && BANNED_TEST_IMPORT_RE.test(content)) {
    return {
      action: 'deny',
      ruleId: 'G4_BANNED_TEST_AND_MOCK_BAN',
      reason: `BLOCKED [G4_BANNED_TEST_AND_MOCK_BAN]: Banned test/mock framework import in '${pathForCheck}'. Use seeded DST and live runtime verification.`,
    }
  }
  if (!isPatternHolder && MOCK_HTTP_SERVER_RE.test(content)) {
    return {
      action: 'deny',
      ruleId: 'G4_BANNED_TEST_AND_MOCK_BAN',
      reason: `BLOCKED [G4_BANNED_TEST_AND_MOCK_BAN]: Mock http.createServer() in '${pathForCheck}' is banned. Verify against real ephemeral cells or live endpoints.`,
    }
  }

  const isSimCore =
    pathForCheck === 'projects/monad/src/sim/monad-sim.ts' ||
    pathForCheck === 'src/sim/monad-sim.ts' ||
    pathForCheck === 'utilities/guardrails/guardrail-core.mjs'
  if (isSimCore && SIM_NONDETERMINISM_RE.test(content)) {
    return {
      action: 'deny',
      ruleId: 'G5_WRITE_TIME_HYGIENE_GATE',
      reason: `BLOCKED [G5_WRITE_TIME_HYGIENE_GATE]: Nondeterministic ambient clock/RNG/env inside deterministic core '${pathForCheck}'.`,
    }
  }

  if (/\.(?:[cm]?[jt]sx?|jsonc)$/.test(pathForCheck) && !pathForCheck.endsWith('.d.ts') && !pathForCheck.endsWith('.gen.ts')) {
    const comments = extractCommentsLexically(content)
    for (const comment of comments) {
      if (!pathForCheck.endsWith('.jsonc') && PERMITTED_DIRECTIVE_RE.test(comment.text)) {
        continue
      }
      return {
        action: 'deny',
        ruleId: 'G5_WRITE_TIME_HYGIENE_GATE',
        reason: `BLOCKED [G5_WRITE_TIME_HYGIENE_GATE]: Zero-comment violation in '${pathForCheck}' line ${comment.line} (${comment.text.slice(0, 64)}). Remove comments and record rationale in the commit message.`,
      }
    }
  }
  return null
}

function checkShellCommand(ctx, allowHostUi) {
  const cmd = String(ctx.commandLine || '').trim()
  if (!cmd) return null
  const normCwd = pathPosix.resolve((ctx.cwd || '/').replace(/\\/g, '/'))
  const inHerdingCats =
    Boolean(ctx.isHerdingCatsRepo) ||
    normCwd === CANONICAL_HERDING_CATS_MAIN ||
    normCwd.startsWith(`${CANONICAL_HERDING_CATS_MAIN}/`) ||
    normCwd.includes('/worktrees/herding-cats/') ||
    /\b(?:herding-cats|projects\/monad|projects\/brain-portal|@herding-cats\/)/.test(cmd)

  if (UNSIGNED_COMMIT_BYPASS_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G3_RAW_PROD_DEPLOY_AND_IAC_BAN',
      reason: 'BLOCKED [G3_RAW_PROD_DEPLOY_AND_IAC_BAN]: Disabling SSH commit signing (--no-gpg-sign / commit.gpgsign=false) is forbidden.',
    }
  }
  if (LOCAL_IAC_COMMAND_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G3_RAW_PROD_DEPLOY_AND_IAC_BAN',
      reason: 'BLOCKED [G3_RAW_PROD_DEPLOY_AND_IAC_BAN]: Local Terraform/OpenTofu execution is forbidden. Use the authorized cloud runner.',
    }
  }
  if (RAW_WRANGLER_DEPLOY_RE.test(cmd) && !ctx.githubActionsEnv && !EPHEMERAL_CELL_MARKER_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G3_RAW_PROD_DEPLOY_AND_IAC_BAN',
      reason: 'BLOCKED [G3_RAW_PROD_DEPLOY_AND_IAC_BAN]: Raw workstation wrangler deploy is forbidden. Push to refs/heads/land/<branch> for Cloud Merge Train Blue/Green rollout, or use monad cell.',
    }
  }
  if (
    (normCwd === CANONICAL_HERDING_CATS_MAIN || cmd.includes(`-C ${CANONICAL_HERDING_CATS_MAIN}`)) &&
    /\bgit\s+(?:-C\s+\S+\s+)?(?:commit|merge|rebase|reset|cherry-pick|clean|restore|am|apply)\b/.test(cmd)
  ) {
    return {
      action: 'deny',
      ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
      reason: `BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: Mutating git operation in canonical local main '${CANONICAL_HERDING_CATS_MAIN}' is forbidden. Use an isolated git worktree.`,
    }
  }
  if (inHerdingCats && HERDING_MAIN_PUSH_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
      reason: 'BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: Direct push to main on herding-cats is forbidden. Push via: git push origin HEAD:refs/heads/land/<branch>.',
    }
  }
  if ((inHerdingCats || /disusered\/herding-cats/.test(cmd)) && /\bgh\s+pr\s+create\b/.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
      reason: 'BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: GitHub PRs are retired in disusered/herding-cats (95c2de5). Land directly via: git push origin HEAD:refs/heads/land/<branch>.',
    }
  }
  if (!allowHostUi && SHELL_HOST_UI_WRITE_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G1_MONAD_HOST_UI_CODE_BAN',
      reason: 'BLOCKED [G1_MONAD_HOST_UI_CODE_BAN]: Shell write into compiled Monad host UI is forbidden. Use /mcp/canvas (canvas_save) or /mcp/design (design_system_save).',
    }
  }
  if (inHerdingCats && BANNED_TEST_COMMAND_RE.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G4_BANNED_TEST_AND_MOCK_BAN',
      reason: 'BLOCKED [G4_BANNED_TEST_AND_MOCK_BAN]: Playwright, Vitest, Jest, and unit/E2E test commands are banned in herding-cats. Run seeded DST (pnpm --dir projects/monad run sim) and live cell/browser checks.',
    }
  }
  if (SUBPROCESS_NEEDS_STDIN_RE.test(cmd) && !/<(?:\s*\/dev\/null|<)/.test(cmd) && !/\|\s*(?:claude|codex)\b/.test(cmd)) {
    if (ctx.harness === 'antigravity' || ctx.harness === 'claude') {
      return {
        action: 'rewrite',
        ruleId: 'G6_ANTI_HANG_SUBPROCESS_GUARD',
        rewrittenCommand: `${cmd} < /dev/null`,
        reason: 'Appended < /dev/null to non-interactive claude/codex invocation to prevent stdin hang.',
      }
    }
    return {
      action: 'deny',
      ruleId: 'G6_ANTI_HANG_SUBPROCESS_GUARD',
      reason: 'BLOCKED [G6_ANTI_HANG_SUBPROCESS_GUARD]: Redirect stdin from /dev/null (< /dev/null) when running claude -p or codex exec.',
    }
  }
  if (FOREGROUND_DEV_SERVER_RE.test(cmd) && !ctx.isDaemon && !cmd.endsWith('&') && !/^timeout\b/.test(cmd)) {
    return {
      action: 'deny',
      ruleId: 'G6_ANTI_HANG_SUBPROCESS_GUARD',
      reason: 'BLOCKED [G6_ANTI_HANG_SUBPROCESS_GUARD]: Unbounded foreground dev server blocked. Set IsDaemon: true, use monad cell, or wrap with timeout.',
    }
  }
  if (inHerdingCats && LAND_PUSH_RE.test(cmd)) {
    return {
      action: 'auto_allow',
      ruleId: 'G2_LAND_PUSH_ALLOW',
      reason: 'Sanctioned Herding Cats Cloud Merge Train landing ref push.',
    }
  }
  if (SANCTIONED_SIM_OR_CHECK_RE.test(cmd)) {
    return {
      action: 'auto_allow',
      ruleId: 'G4_SANCTIONED_SIM_ALLOW',
      reason: 'Sanctioned deterministic simulation or verification check.',
    }
  }
  if (ASK_FIRST_DESTRUCTIVE_RE.test(cmd)) {
    return {
      action: 'ask_first',
      ruleId: 'G0_ASK_FIRST_BOUNDARY',
      reason: 'Destructive, secret-reading, or external-publishing operation requires explicit user approval.',
    }
  }
  return null
}

function checkGitHookEvent(ctx, allowHostUi) {
  if (ctx.gitHook === 'pre-commit') {
    const top = pathPosix.resolve((ctx.gitTopLevel || ctx.cwd || '/').replace(/\\/g, '/'))
    if (top === CANONICAL_HERDING_CATS_MAIN) {
      return {
        action: 'deny',
        ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
        reason: `BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: Agent commits directly on canonical local main '${CANONICAL_HERDING_CATS_MAIN}' are forbidden. Commit inside an isolated worktree.`,
      }
    }
    const targets = Array.isArray(ctx.targets) ? ctx.targets : []
    if (targets.length > TARGET_PATHS_MAX) {
      throw new GuardrailLimitError('TARGET_PATHS_MAX', targets.length, TARGET_PATHS_MAX)
    }
    for (const t of targets) {
      const hit = checkFileTargetAndContent(t, top, allowHostUi, true)
      if (hit) return hit
    }
    return null
  }
  if (ctx.gitHook === 'pre-push') {
    const remoteUrl = String(ctx.remoteUrl || '')
    const pushRefs = Array.isArray(ctx.pushRefs) ? ctx.pushRefs : []
    if (/herding-cats/.test(remoteUrl)) {
      for (const ref of pushRefs) {
        if (ref.remoteRef === 'refs/heads/main') {
          return {
            action: 'deny',
            ruleId: 'G2_LOCAL_MAIN_AND_LAND_FLOW',
            reason: 'BLOCKED [G2_LOCAL_MAIN_AND_LAND_FLOW]: Agent push directly to refs/heads/main on herding-cats is forbidden. Push to refs/heads/land/<branch>.',
          }
        }
      }
    }
  }
  return null
}

export function evaluateGuardrailEvent(ctx) {
  if (!ctx || typeof ctx !== 'object') {
    throw new GuardrailInputError('Guardrail context must be a non-null object')
  }
  const mode = derivePromptMode(
    ctx.userPrompt,
    ctx.sessionUiLock,
    ctx.sessionAllowHostUi,
    ctx.allowHostUiEnv,
  )
  const finalize = (decision) => {
    const out = {
      ...decision,
      sessionModePatch: { uiLock: mode.uiLock, allowHostUi: mode.allowHostUi },
    }
    assertInternalInvariant(VALID_ACTIONS.has(out.action), `Invalid action ${out.action}`)
    assertInternalInvariant(typeof out.ruleId === 'string' && out.ruleId.length > 0, 'ruleId must be non-empty')
    return out
  }

  if (ctx.event === 'PreInvocation' || ctx.event === 'UserPromptSubmit' || ctx.event === 'SessionStart') {
    return finalize({ action: 'allow', ruleId: 'G0_PROMPT_RECORDED', reason: 'Session mode updated.' })
  }

  if (ctx.event === 'Stop') {
    const normalStop = !ctx.terminationReason || ctx.terminationReason === 'NO_TOOL_CALL'
    if (
      normalStop &&
      !ctx.stopHookActive &&
      ctx.hasUnverifiedAheadCommit === true &&
      ctx.headSha &&
      ctx.alreadyBlockedCommit !== ctx.headSha
    ) {
      return finalize({
        action: 'block_stop',
        ruleId: 'G7_STOP_COMMIT_AND_HYGIENE_GATE',
        reason: `BLOCKED [G7_STOP_COMMIT_AND_HYGIENE_GATE]: Commit ${String(ctx.headSha).slice(0, 12)} failed git verify-commit HEAD. Re-commit with git commit -S and verify before stopping.`,
      })
    }
    return finalize({ action: 'allow', ruleId: 'G7_STOP_CLEAN', reason: 'Stop gate passed.' })
  }

  if (ctx.gitHook) {
    const gitHit = checkGitHookEvent(ctx, mode.allowHostUi)
    if (gitHit) return finalize(gitHit)
    return finalize({ action: 'allow', ruleId: 'G0_GIT_CLEAN', reason: 'Git hook passed.' })
  }

  const targets = Array.isArray(ctx.targets) ? ctx.targets : []
  if (targets.length > TARGET_PATHS_MAX) {
    throw new GuardrailLimitError('TARGET_PATHS_MAX', targets.length, TARGET_PATHS_MAX)
  }
  for (const target of targets) {
    const fileHit = checkFileTargetAndContent(target, ctx.cwd, mode.allowHostUi, false)
    if (fileHit) return finalize(fileHit)
  }

  if (ctx.commandLine) {
    const cmdHit = checkShellCommand(ctx, mode.allowHostUi)
    if (cmdHit) return finalize(cmdHit)
  }

  return finalize({ action: 'allow', ruleId: 'G0_ALLOW', reason: 'Allowed.' })
}
