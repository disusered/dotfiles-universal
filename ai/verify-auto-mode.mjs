#!/usr/bin/env node
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const VERBAL_GATE_PATTERNS = [
  { label: "When to ask first heading", regex: /^#{1,6}\s+When to ask first\b/im },
  {
    label: "ask before push/PR/deploy/external write",
    regex: /\bask before (?:any )?(?:push|pushing|pr|pull request|deploy|deploying|external write)\b/i,
  },
  { label: "wait for explicit approval", regex: /\bwait for explicit approval\b/i },
  { label: "Silence is not approval", regex: /\bSilence is not approval\b/i },
  { label: "obtain explicit authorization", regex: /\bobtain (?:the )?explicit authorization\b/i },
];

const CLAUDE_PUSH_PR_SOFT_DENY_REGEX =
  /\b(?:git\s+push|gh\s+pr\s+(?:create|merge)|direct\s+pushes|pr\s+creation)\b/i;

const REQUIRED_CLAUDE_ENV_MARKERS = ["disusered/*", "iteramind/*", "club-tijuana/*"];

const REQUIRED_ANTIGRAVITY_DENY = [
  "command(git commit --no-gpg-sign)",
  "command(git -c commit.gpgsign=false)",
];

const PROSE_FILES = [
  "ai/agent-instructions/AGENTS.md",
  "ai/chatgpt/instructions.md",
  "ai/claude/desktop/instructions.md",
  "ai/agent-skills/okf-shared-bundle/SKILL.md",
  "ai/agent-skills/xbol-knowledge-ops/SKILL.md",
];

function readJsonChecked(filePath, relPath, diagnostics) {
  try {
    return JSON.parse(readFileSync(filePath, "utf8"));
  } catch (error) {
    diagnostics.push({
      code: "json.invalid",
      path: relPath,
      message: `Invalid JSON in ${relPath}: ${String(error)}`,
    });
    return null;
  }
}

function checkAntigravityManaged(dotfilesRoot, diagnostics) {
  const permRel = "ai/antigravity-cli/permissions.json";
  const perm = readJsonChecked(join(dotfilesRoot, permRel), permRel, diagnostics);
  if (perm) {
    if (!Array.isArray(perm.ask) || perm.ask.length > 0) {
      diagnostics.push({
        code: "antigravity.cli-static-ask",
        path: permRel,
        message: `Expected empty ask array in ${permRel}, got ${Array.isArray(perm.ask) ? perm.ask.length : typeof perm.ask}.`,
      });
    }
    const deny = Array.isArray(perm.deny) ? perm.deny : [];
    for (const required of REQUIRED_ANTIGRAVITY_DENY) {
      if (!deny.includes(required)) {
        diagnostics.push({
          code: "antigravity.missing-signing-deny",
          path: permRel,
          message: `Missing required signing deny rule "${required}" in ${permRel}.`,
        });
      }
    }
    const allowSet = new Set(Array.isArray(perm.allow) ? perm.allow : []);
    const retire = Array.isArray(perm.retire) ? perm.retire : [];
    const overlap = retire.filter((entry) => allowSet.has(entry));
    if (overlap.length > 0) {
      diagnostics.push({
        code: "antigravity.allow-retire-overlap",
        path: permRel,
        message: `Entries present in both allow and retire in ${permRel}: ${overlap.join(", ")}`,
      });
    }
  }

  const grantsRel = "ai/antigravity-cli/global-grants.json";
  const grants = readJsonChecked(join(dotfilesRoot, grantsRel), grantsRel, diagnostics);
  if (grants && (!Array.isArray(grants.ask) || grants.ask.length > 0)) {
    diagnostics.push({
      code: "antigravity.desktop-static-ask",
      path: grantsRel,
      message: `Expected empty ask array in ${grantsRel}, got ${Array.isArray(grants.ask) ? grants.ask.length : typeof grants.ask}.`,
    });
  }
}

function checkAntigravityLive(homeDir, diagnostics) {
  const liveCli = join(homeDir, ".gemini/antigravity-cli/settings.json");
  if (existsSync(liveCli)) {
    const parsed = readJsonChecked(liveCli, liveCli, diagnostics);
    if (parsed) {
      if (parsed.agentMode !== "auto") {
        diagnostics.push({
          code: "antigravity.live-agent-mode",
          path: liveCli,
          message: `Live agentMode is "${String(parsed.agentMode)}" (expected "auto").`,
        });
      }
      const askCount = Array.isArray(parsed.permissions?.ask) ? parsed.permissions.ask.length : -1;
      if (askCount !== 0) {
        diagnostics.push({
          code: "antigravity.live-cli-ask",
          path: liveCli,
          message: `Live CLI permissions.ask has ${askCount} entries (expected 0). Run rotz install ai/antigravity-cli.`,
        });
      }
    }
  }

  const liveDesktop = join(homeDir, ".gemini/config/config.json");
  if (existsSync(liveDesktop)) {
    const parsed = readJsonChecked(liveDesktop, liveDesktop, diagnostics);
    if (parsed) {
      const askCount = Array.isArray(parsed.userSettings?.globalPermissionGrants?.ask)
        ? parsed.userSettings.globalPermissionGrants.ask.length
        : -1;
      if (askCount !== 0) {
        diagnostics.push({
          code: "antigravity.live-desktop-ask",
          path: liveDesktop,
          message: `Live Desktop globalPermissionGrants.ask has ${askCount} entries (expected 0). Run rotz install ai/antigravity-cli.`,
        });
      }
    }
  }
}

function checkClaudeSettings(dotfilesRoot, diagnostics) {
  const rel = "ai/claude/settings.json";
  const parsed = readJsonChecked(join(dotfilesRoot, rel), rel, diagnostics);
  if (!parsed) return;

  if (parsed.permissions?.defaultMode !== "auto") {
    diagnostics.push({
      code: "claude.default-mode",
      path: rel,
      message: `Claude permissions.defaultMode is "${String(parsed.permissions?.defaultMode)}" (expected "auto").`,
    });
  }

  if (Array.isArray(parsed.permissions?.ask) && parsed.permissions.ask.length > 0) {
    diagnostics.push({
      code: "claude.static-ask",
      path: rel,
      message: `Claude permissions.ask has ${parsed.permissions.ask.length} entries (expected empty/absent).`,
    });
  }

  const envText = Array.isArray(parsed.autoMode?.environment)
    ? parsed.autoMode.environment.join("\n")
    : "";
  for (const marker of REQUIRED_CLAUDE_ENV_MARKERS) {
    if (!envText.includes(marker)) {
      diagnostics.push({
        code: "claude.auto-mode-env-missing",
        path: rel,
        message: `Claude autoMode.environment is missing "${marker}".`,
      });
    }
  }

  const softDeny = Array.isArray(parsed.autoMode?.soft_deny) ? parsed.autoMode.soft_deny : [];
  for (const entry of softDeny) {
    if (typeof entry === "string" && CLAUDE_PUSH_PR_SOFT_DENY_REGEX.test(entry)) {
      diagnostics.push({
        code: "claude.push-pr-soft-deny",
        path: rel,
        message: `Found push/PR soft_deny override in ${rel}: ${entry}`,
      });
    }
  }
}

function checkCodexRules(dotfilesRoot, runCodexExecpolicy, diagnostics) {
  const rel = "ai/codex/rules/default.rules";
  const abs = join(dotfilesRoot, rel);
  const content = readFileSync(abs, "utf8");
  if (/decision\s*=\s*"prompt"/.test(content)) {
    diagnostics.push({
      code: "codex.static-prompt-rule",
      path: rel,
      message: `Found static decision = "prompt" rule in ${rel}.`,
    });
  }

  if (!runCodexExecpolicy) return;

  const probes = [
    { args: ["git", "push", "origin", "feature/test"], expectDecision: undefined },
    { args: ["tofu", "fmt", "-recursive"], expectDecision: undefined },
    { args: ["tofu", "apply"], expectDecision: "forbidden" },
    { args: ["git", "commit", "--no-gpg-sign", "-m", "test"], expectDecision: "forbidden" },
  ];

  for (const probe of probes) {
    const res = spawnSync(
      "codex",
      ["execpolicy", "check", "--rules", abs, "--", ...probe.args],
      { encoding: "utf8" },
    );
    if (res.status !== 0) {
      diagnostics.push({
        code: "codex.execpolicy-error",
        path: rel,
        message: `codex execpolicy check failed for "${probe.args.join(" ")}": ${res.stderr.trim()}`,
      });
      continue;
    }
    let parsed;
    try {
      parsed = JSON.parse(res.stdout);
    } catch (error) {
      diagnostics.push({
        code: "codex.execpolicy-invalid-output",
        path: rel,
        message: `Invalid JSON from codex execpolicy check: ${String(error)}`,
      });
      continue;
    }
    if (parsed.decision !== probe.expectDecision) {
      diagnostics.push({
        code: "codex.execpolicy-mismatch",
        path: rel,
        message: `Expected decision=${String(probe.expectDecision)} for "${probe.args.join(" ")}", got ${String(parsed.decision)}.`,
      });
    }
  }
}

function checkProseFiles(dotfilesRoot, diagnostics) {
  for (const rel of PROSE_FILES) {
    const abs = join(dotfilesRoot, rel);
    if (!existsSync(abs)) {
      diagnostics.push({
        code: "prose.missing-file",
        path: rel,
        message: `Expected instruction/skill file "${rel}" is missing.`,
      });
      continue;
    }
    const content = readFileSync(abs, "utf8");
    for (const pattern of VERBAL_GATE_PATTERNS) {
      if (pattern.regex.test(content)) {
        diagnostics.push({
          code: "prose.verbal-approval-gate",
          path: rel,
          message: `Found verbal approval gate (${pattern.label}) in ${rel}.`,
        });
      }
    }
  }
}

export function verifyDotfilesAutoMode({
  dotfilesRoot,
  homeDir = null,
  runCodexExecpolicy = true,
}) {
  const diagnostics = [];
  checkAntigravityManaged(dotfilesRoot, diagnostics);
  if (homeDir) checkAntigravityLive(homeDir, diagnostics);
  checkClaudeSettings(dotfilesRoot, diagnostics);
  checkCodexRules(dotfilesRoot, runCodexExecpolicy, diagnostics);
  checkProseFiles(dotfilesRoot, diagnostics);
  return diagnostics;
}

function writeCleanFixture(root, homeDir) {
  const dirs = [
    "ai/antigravity-cli",
    "ai/claude/desktop",
    "ai/codex/rules",
    "ai/agent-instructions",
    "ai/chatgpt",
    "ai/agent-skills/okf-shared-bundle",
    "ai/agent-skills/xbol-knowledge-ops",
  ];
  for (const dir of dirs) mkdirSync(join(root, dir), { recursive: true });
  mkdirSync(join(homeDir, ".gemini/antigravity-cli"), { recursive: true });
  mkdirSync(join(homeDir, ".gemini/config"), { recursive: true });

  writeFileSync(
    join(root, "ai/antigravity-cli/permissions.json"),
    JSON.stringify({
      allow: ["command(git status)"],
      ask: [],
      deny: REQUIRED_ANTIGRAVITY_DENY,
      retire: ["command(git push)"],
    }),
  );
  writeFileSync(
    join(root, "ai/antigravity-cli/global-grants.json"),
    JSON.stringify({ allow: ["mcp(brain-portal/*)"], ask: [], retire: [] }),
  );
  writeFileSync(
    join(homeDir, ".gemini/antigravity-cli/settings.json"),
    JSON.stringify({ agentMode: "auto", permissions: { allow: [], ask: [], deny: [] } }),
  );
  writeFileSync(
    join(homeDir, ".gemini/config/config.json"),
    JSON.stringify({ userSettings: { globalPermissionGrants: { allow: [], ask: [] } } }),
  );
  writeFileSync(
    join(root, "ai/claude/settings.json"),
    JSON.stringify({
      permissions: { defaultMode: "auto", allow: [] },
      autoMode: {
        environment: ["disusered/*", "iteramind/*", "club-tijuana/*"],
        soft_deny: ["$defaults"],
      },
    }),
  );
  writeFileSync(
    join(root, "ai/codex/rules/default.rules"),
    [
      'prefix_rule(pattern = ["git", "commit", "--no-gpg-sign"], decision = "forbidden")',
      'prefix_rule(pattern = [["tofu", "terraform"], ["init", "plan", "apply", "destroy"]], decision = "forbidden")',
      "",
    ].join("\n"),
  );
  for (const rel of PROSE_FILES) {
    writeFileSync(join(root, rel), "# Clean\n");
  }
}

function runSelfCheck() {
  const base = mkdtempSync(join(tmpdir(), "dotfiles-auto-mode-sim-"));
  try {
    const root = join(base, "dotfiles");
    const homeDir = join(base, "home");
    writeCleanFixture(root, homeDir);
    assert.deepEqual(
      verifyDotfilesAutoMode({ dotfilesRoot: root, homeDir, runCodexExecpolicy: true }),
      [],
    );

    const mutations = [
      {
        name: "cli static ask",
        code: "antigravity.cli-static-ask",
        mutate: () => {
          const p = join(root, "ai/antigravity-cli/permissions.json");
          const d = JSON.parse(readFileSync(p, "utf8"));
          d.ask = ["command(git push)"];
          writeFileSync(p, JSON.stringify(d));
        },
      },
      {
        name: "allow/retire overlap",
        code: "antigravity.allow-retire-overlap",
        mutate: () => {
          const p = join(root, "ai/antigravity-cli/permissions.json");
          const d = JSON.parse(readFileSync(p, "utf8"));
          d.retire.push("command(git status)");
          writeFileSync(p, JSON.stringify(d));
        },
      },
      {
        name: "desktop static ask",
        code: "antigravity.desktop-static-ask",
        mutate: () => {
          const p = join(root, "ai/antigravity-cli/global-grants.json");
          const d = JSON.parse(readFileSync(p, "utf8"));
          d.ask = ["mcp(brain-portal/tasks_delete)"];
          writeFileSync(p, JSON.stringify(d));
        },
      },
      {
        name: "live cli agentMode not auto",
        code: "antigravity.live-agent-mode",
        mutate: () => {
          const p = join(homeDir, ".gemini/antigravity-cli/settings.json");
          writeFileSync(p, JSON.stringify({ agentMode: null, permissions: { ask: [] } }));
        },
      },
      {
        name: "live desktop ask non-empty",
        code: "antigravity.live-desktop-ask",
        mutate: () => {
          const p = join(homeDir, ".gemini/config/config.json");
          writeFileSync(
            p,
            JSON.stringify({
              userSettings: { globalPermissionGrants: { allow: [], ask: ["mcp(a/b)"] } },
            }),
          );
        },
      },
      {
        name: "claude push/pr soft_deny",
        code: "claude.push-pr-soft-deny",
        mutate: () => {
          const p = join(root, "ai/claude/settings.json");
          const d = JSON.parse(readFileSync(p, "utf8"));
          d.autoMode.soft_deny.push("Bash(gh pr merge:*)");
          writeFileSync(p, JSON.stringify(d));
        },
      },
      {
        name: "codex static prompt rule",
        code: "codex.static-prompt-rule",
        mutate: () => {
          const p = join(root, "ai/codex/rules/default.rules");
          writeFileSync(
            p,
            readFileSync(p, "utf8") + 'prefix_rule(pattern = ["git", "push"], decision = "prompt")\n',
          );
        },
      },
      {
        name: "codex tofu fmt blocked",
        code: "codex.execpolicy-mismatch",
        mutate: () => {
          const p = join(root, "ai/codex/rules/default.rules");
          writeFileSync(
            p,
            [
              'prefix_rule(pattern = ["git", "commit", "--no-gpg-sign"], decision = "forbidden")',
              'prefix_rule(pattern = [["tofu", "terraform"]], decision = "forbidden")',
              "",
            ].join("\n"),
          );
        },
      },
      {
        name: "prose verbal approval gate",
        code: "prose.verbal-approval-gate",
        mutate: () => {
          writeFileSync(
            join(root, "ai/agent-instructions/AGENTS.md"),
            "### When to ask first\n\nAsk before any push.\n",
          );
        },
      },
    ];

    for (const m of mutations) {
      writeCleanFixture(root, homeDir);
      m.mutate();
      const diags = verifyDotfilesAutoMode({
        dotfilesRoot: root,
        homeDir,
        runCodexExecpolicy: true,
      });
      assert.ok(
        diags.some((d) => d.code === m.code),
        `mutation "${m.name}" did not trigger ${m.code}; got ${JSON.stringify(diags)}`,
      );
    }

    process.stdout.write(
      JSON.stringify({ ok: true, selfCheck: true, mutationsKilled: mutations.length }, null, 2) +
        "\n",
    );
  } finally {
    rmSync(base, { recursive: true, force: true });
  }
}

const isMain = process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  if (process.argv.includes("--self-check")) {
    runSelfCheck();
  } else {
    const dotfilesRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
    const diagnostics = verifyDotfilesAutoMode({
      dotfilesRoot,
      homeDir: homedir(),
      runCodexExecpolicy: true,
    });
    process.stdout.write(
      JSON.stringify({ ok: diagnostics.length === 0, count: diagnostics.length, diagnostics }, null, 2) +
        "\n",
    );
    process.exit(diagnostics.length === 0 ? 0 : 1);
  }
}
