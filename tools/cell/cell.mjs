#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const CELLS_ROOT = "/tmp/cells";
const ALLOWED_NETWORKS = new Set(["none", "slirp4netns", "host"]);
const SLUG_RE = /^[a-z0-9][a-z0-9_-]{0,47}$/;
const ENV_NAME_RE = /^[A-Z_][A-Z0-9_]*$/;

function fail(message) {
  process.stderr.write(`cell: ${message}\n`);
  process.exit(1);
}

function run(cmd, args, options = {}) {
  const started = Date.now();
  const res = spawnSync(cmd, args, {
    encoding: "utf8",
    maxBuffer: 16 * 1024 * 1024,
    ...options,
  });
  return {
    status: res.status ?? 1,
    stdout: res.stdout ?? "",
    stderr: res.stderr ?? "",
    elapsed_ms: Date.now() - started,
    error: res.error,
  };
}

function mustRun(cmd, args, options = {}) {
  const res = run(cmd, args, options);
  if (res.error) fail(`${cmd} failed: ${res.error.message}`);
  if (res.status !== 0) {
    fail(`${cmd} ${args.join(" ")} exited ${res.status}\n${res.stderr || res.stdout}`);
  }
  return res;
}

function parseSpec(specPath) {
  const resolved = path.resolve(specPath);
  if (!fs.existsSync(resolved)) fail(`spec not found: ${resolved}`);
  const raw = JSON.parse(fs.readFileSync(resolved, "utf8"));
  if (!raw || typeof raw !== "object") fail("spec must be a JSON object");
  if (typeof raw.name !== "string" || !SLUG_RE.test(raw.name)) {
    fail("spec.name must match ^[a-z0-9][a-z0-9_-]{0,47}$");
  }
  if (typeof raw.repo !== "string" || !fs.existsSync(path.join(raw.repo, ".git"))) {
    fail(`spec.repo must be an existing git repository: ${raw.repo}`);
  }
  if (typeof raw.image !== "string" || raw.image.trim().length === 0) {
    fail("spec.image is required");
  }
  if (!ALLOWED_NETWORKS.has(raw.network)) {
    fail(`spec.network must be one of: ${[...ALLOWED_NETWORKS].join(", ")}`);
  }
  const res = raw.resources;
  if (!res || typeof res.cpus !== "number" || res.cpus <= 0) {
    fail("spec.resources.cpus must be a positive number");
  }
  if (typeof res.memory !== "string" || !/^[0-9]+[mMgG]$/.test(res.memory)) {
    fail("spec.resources.memory must match ^[0-9]+[mMgG]$ (e.g. 2g, 512m)");
  }
  if (!Number.isInteger(res.pids_limit) || res.pids_limit < 16) {
    fail("spec.resources.pids_limit must be an integer >= 16");
  }
  const paths = Array.isArray(raw.paths) ? raw.paths : [];
  for (const p of paths) {
    if (typeof p !== "string" || p.length === 0 || path.isAbsolute(p) || p.includes("..")) {
      fail(`invalid sparse path in spec.paths: ${p}`);
    }
  }
  const envPassthrough = Array.isArray(raw.env_passthrough) ? raw.env_passthrough : [];
  for (const name of envPassthrough) {
    if (typeof name !== "string" || !ENV_NAME_RE.test(name)) {
      fail(`invalid env var in spec.env_passthrough: ${name}`);
    }
  }
  const skills = Array.isArray(raw.skills) ? raw.skills : [];
  for (const s of skills) {
    if (typeof s !== "string" || !fs.existsSync(s)) {
      fail(`skill path not found: ${s}`);
    }
  }
  const mcps = raw.mcps && typeof raw.mcps === "object" ? raw.mcps : {};
  if (!Array.isArray(raw.spec) || raw.spec.length === 0) {
    fail("spec.spec must be a non-empty array of verifiable checks");
  }
  const checks = raw.spec.map((c, idx) => {
    if (!c || typeof c.name !== "string" || typeof c.cmd !== "string") {
      fail(`spec.spec[${idx}] requires string name and cmd`);
    }
    if (!Number.isInteger(c.timeout_sec) || c.timeout_sec < 1) {
      fail(`spec.spec[${idx}].timeout_sec must be an integer >= 1`);
    }
    return {
      name: c.name,
      cmd: c.cmd,
      timeout_sec: c.timeout_sec,
      must_pass: c.must_pass !== false,
    };
  });
  return {
    spec_path: resolved,
    name: raw.name,
    repo: path.resolve(raw.repo),
    paths,
    image: raw.image.trim(),
    network: raw.network,
    resources: { cpus: res.cpus, memory: res.memory, pids_limit: res.pids_limit },
    env_passthrough: envPassthrough,
    mcps,
    skills: skills.map((s) => path.resolve(s)),
    checks,
  };
}

function renderFreehandPrompt(spec, skillFiles) {
  const scopeText = spec.paths.length > 0 ? spec.paths.join(", ") : "full repository";
  const mcpNames = Object.keys(spec.mcps);
  const lines = [
    `# Cell: ${spec.name}`,
    "",
    "## Runtime",
    `- Workspace: /workspace (isolated git clone; scoped paths: ${scopeText}).`,
    `- Container: ${spec.image} | CPUs: ${spec.resources.cpus} | RAM: ${spec.resources.memory} | PIDs: ${spec.resources.pids_limit} | Network: ${spec.network}.`,
    "- Host filesystem, home directory, SSH keys, and unrelated repositories are not mounted.",
    "- Read-only task bundle: /cell (PROMPT.md, mcp.json, verify.sh, skills/).",
    "",
    "## Tools & Context",
    mcpNames.length > 0
      ? `- Task MCP servers in /cell/mcp.json (inspect on demand): ${mcpNames.join(", ")}.`
      : "- Task MCP servers: none configured.",
    skillFiles.length > 0
      ? `- Task skills in /cell/skills/: ${skillFiles.join(", ")}.`
      : "- Task skills: none mounted.",
    "",
    "## Verifiable Spec",
    "- Run `/cell/verify.sh` inside the container (or `cell verify` on host) to evaluate all executable checks and metrics.",
    `- Checks: ${spec.checks.map((c) => c.name).join(", ")}.`,
    "- No persistent memory store exists. Verify everything directly against files and executable output.",
  ];
  return `${lines.join("\n")}\n`;
}

function renderVerifyScript(checks) {
  const lines = ["#!/usr/bin/env sh", "set -u", "status=0"];
  for (const check of checks) {
    lines.push(`printf '=== CHECK: %s ===\\n' ${JSON.stringify(check.name)}`);
    lines.push(`timeout ${check.timeout_sec} sh -lc ${JSON.stringify(check.cmd)}`);
    lines.push("rc=$?");
    lines.push(`printf '=== EXIT(%s): %s ===\\n' ${JSON.stringify(check.name)} "$rc"`);
    if (check.must_pass) {
      lines.push('if [ "$rc" -ne 0 ]; then status=1; fi');
    }
  }
  lines.push('exit "$status"');
  return `${lines.join("\n")}\n`;
}

function cloneScopedWorkspace(spec, workspaceDir) {
  mustRun("git", [
    "clone",
    "--depth=1",
    "--no-checkout",
    `file://${spec.repo}`,
    workspaceDir,
  ]);
  if (spec.paths.length > 0) {
    mustRun("git", ["-C", workspaceDir, "sparse-checkout", "init", "--cone"]);
    mustRun("git", ["-C", workspaceDir, "sparse-checkout", "set", ...spec.paths]);
  }
  mustRun("git", ["-C", workspaceDir, "checkout", "HEAD"]);
  mustRun("git", ["-C", workspaceDir, "config", "user.name", "cell-runner"]);
  mustRun("git", ["-C", workspaceDir, "config", "user.email", "cell@localhost"]);
  mustRun("git", ["-C", workspaceDir, "config", "commit.gpgsign", "false"]);
}

function startCell(spec, requestedRunId) {
  const stamp = new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14);
  const rand = crypto.randomBytes(3).toString("hex");
  const runId = requestedRunId || `${spec.name}-${stamp}-${rand}`;
  if (!SLUG_RE.test(runId)) fail(`invalid run-id: ${runId}`);
  const runDir = path.join(CELLS_ROOT, runId);
  if (fs.existsSync(runDir)) fail(`cell run already exists: ${runDir}`);
  const workspaceDir = path.join(runDir, "workspace");
  const cellDir = path.join(runDir, "cell");
  const skillsDir = path.join(cellDir, "skills");
  const receiptsDir = path.join(runDir, "receipts");
  fs.mkdirSync(skillsDir, { recursive: true });
  fs.mkdirSync(receiptsDir, { recursive: true });

  cloneScopedWorkspace(spec, workspaceDir);

  const mountedSkillNames = [];
  for (const srcPath of spec.skills) {
    const base = path.basename(srcPath);
    const destName =
      base === "SKILL.md" ? `${path.basename(path.dirname(srcPath))}.md` : base;
    fs.cpSync(srcPath, path.join(skillsDir, destName), { recursive: true });
    mountedSkillNames.push(destName);
  }

  fs.writeFileSync(
    path.join(cellDir, "PROMPT.md"),
    renderFreehandPrompt(spec, mountedSkillNames),
    "utf8",
  );
  fs.writeFileSync(
    path.join(cellDir, "mcp.json"),
    `${JSON.stringify({ mcpServers: spec.mcps }, null, 2)}\n`,
    "utf8",
  );
  const verifyPath = path.join(cellDir, "verify.sh");
  fs.writeFileSync(verifyPath, renderVerifyScript(spec.checks), { mode: 0o755 });

  const containerName = `cell-${runId}`;
  const podmanArgs = [
    "run",
    "-d",
    "--init",
    "--name",
    containerName,
    "--hostname",
    runId,
    "--cpus",
    String(spec.resources.cpus),
    "--memory",
    spec.resources.memory,
    "--pids-limit",
    String(spec.resources.pids_limit),
    "--network",
    spec.network,
    "--security-opt",
    "no-new-privileges",
    "--cap-drop",
    "ALL",
    "-v",
    `${workspaceDir}:/workspace:rw`,
    "-v",
    `${cellDir}:/cell:ro`,
    "-w",
    "/workspace",
  ];
  for (const envName of spec.env_passthrough) {
    if (process.env[envName] === undefined) {
      fail(`required env_passthrough variable not set on host: ${envName}`);
    }
    podmanArgs.push("-e", envName);
  }
  podmanArgs.push(spec.image, "sleep", "infinity");
  mustRun("podman", podmanArgs);

  const baseCommit = mustRun("git", ["-C", workspaceDir, "rev-parse", "HEAD"]).stdout.trim();
  const meta = {
    run_id: runId,
    container: containerName,
    created_at: new Date().toISOString(),
    base_commit: baseCommit,
    workspace: workspaceDir,
    cell_dir: cellDir,
    spec,
  };
  fs.writeFileSync(path.join(runDir, "meta.json"), `${JSON.stringify(meta, null, 2)}\n`, "utf8");
  return meta;
}

function loadMeta(runId) {
  const metaPath = path.join(CELLS_ROOT, runId, "meta.json");
  if (!fs.existsSync(metaPath)) fail(`unknown cell run-id: ${runId}`);
  return JSON.parse(fs.readFileSync(metaPath, "utf8"));
}

function parseMetrics(output) {
  const metrics = {};
  for (const line of output.split(/\r?\n/)) {
    const match = line.match(/^METRIC\s+([A-Za-z0-9_.-]+)=([-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*$/);
    if (match) {
      metrics[match[1]] = Number(match[2]);
    }
  }
  return metrics;
}

function verifyCell(meta) {
  const started = Date.now();
  const results = [];
  const metrics = {};
  let allMustPass = true;

  for (const check of meta.spec.checks) {
    const res = run(
      "podman",
      ["exec", meta.container, "timeout", String(check.timeout_sec), "sh", "-lc", check.cmd],
      { timeout: (check.timeout_sec + 5) * 1000 },
    );
    const checkMetrics = parseMetrics(res.stdout);
    Object.assign(metrics, checkMetrics);
    const passed = res.status === 0;
    if (check.must_pass && !passed) allMustPass = false;
    results.push({
      name: check.name,
      must_pass: check.must_pass,
      passed,
      exit_code: res.status,
      elapsed_ms: res.elapsed_ms,
      metrics: checkMetrics,
      stdout_tail: res.stdout.slice(-1000),
      stderr_tail: res.stderr.slice(-1000),
    });
  }

  const receiptsDir = path.join(CELLS_ROOT, meta.run_id, "receipts");
  const existing = fs.readdirSync(receiptsDir).filter((f) => f.endsWith(".json")).length;
  const receipt = {
    seq: existing + 1,
    timestamp: new Date().toISOString(),
    run_id: meta.run_id,
    head: mustRun("git", ["-C", meta.workspace, "rev-parse", "--short", "HEAD"]).stdout.trim(),
    passed: allMustPass,
    elapsed_ms: Date.now() - started,
    metrics,
    checks: results,
  };
  const receiptPath = path.join(receiptsDir, `${String(receipt.seq).padStart(4, "0")}.json`);
  fs.writeFileSync(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, "utf8");
  return { receipt, receiptPath };
}

function printReceipt(receipt, receiptPath) {
  process.stdout.write(`verify ${receipt.run_id} #${receipt.seq} [${receipt.passed ? "PASS" : "FAIL"}] (${receipt.elapsed_ms}ms) head=${receipt.head}\n`);
  for (const c of receipt.checks) {
    const tag = c.passed ? "PASS" : c.must_pass ? "FAIL" : "WARN";
    process.stdout.write(`  [${tag}] ${c.name} exit=${c.exit_code} (${c.elapsed_ms}ms)\n`);
  }
  const metricPairs = Object.entries(receipt.metrics).map(([k, v]) => `${k}=${v}`);
  if (metricPairs.length > 0) {
    process.stdout.write(`  metrics: ${metricPairs.join(" ")}\n`);
  }
  process.stdout.write(`  receipt: ${receiptPath}\n`);
}

function parseFlags(args) {
  const flags = {};
  const positional = [];
  for (let i = 0; i < args.length; i += 1) {
    if (args[i] === "--") {
      flags.rest = args.slice(i + 1);
      break;
    }
    if (args[i].startsWith("--")) {
      const key = args[i].slice(2);
      const next = args[i + 1];
      if (!next || next.startsWith("--")) {
        flags[key] = true;
      } else {
        flags[key] = next;
        i += 1;
      }
    } else {
      positional.push(args[i]);
    }
  }
  return { flags, positional };
}

function cmdInit(outPath) {
  const target = path.resolve(outPath || "cell.json");
  if (fs.existsSync(target)) fail(`refusing to overwrite existing file: ${target}`);
  const sample = {
    name: "task-slice",
    repo: process.cwd(),
    paths: ["."],
    image: "docker.io/library/node:24-bookworm-slim",
    network: "none",
    resources: { cpus: 2, memory: "2g", pids_limit: 256 },
    env_passthrough: [],
    mcps: {},
    skills: [],
    spec: [
      { name: "smoke", cmd: "node -v && echo METRIC score=1", timeout_sec: 30, must_pass: true },
    ],
  };
  fs.writeFileSync(target, `${JSON.stringify(sample, null, 2)}\n`, "utf8");
  process.stdout.write(`wrote ${target}\n`);
}

function cmdUp(args) {
  const { flags, positional } = parseFlags(args);
  if (!positional[0]) fail("usage: cell up <cell.json> [--run-id <id>]");
  const spec = parseSpec(positional[0]);
  const meta = startCell(spec, typeof flags["run-id"] === "string" ? flags["run-id"] : undefined);
  process.stdout.write(`cell ready: ${meta.run_id}\n`);
  process.stdout.write(`  container: ${meta.container}\n`);
  process.stdout.write(`  workspace: ${meta.workspace}\n`);
  process.stdout.write(`  prompt:    ${path.join(meta.cell_dir, "PROMPT.md")}\n`);
}

function cmdExec(args) {
  const { flags, positional } = parseFlags(args);
  const runId = positional[0];
  const cmdArgs = flags.rest && flags.rest.length > 0 ? flags.rest : positional.slice(1);
  if (!runId || cmdArgs.length === 0) fail("usage: cell exec <run-id> -- <cmd...>");
  const meta = loadMeta(runId);
  const started = Date.now();
  const res = spawnSync("podman", ["exec", meta.container, ...cmdArgs], { stdio: "inherit" });
  const elapsed = Date.now() - started;
  const code = res.status ?? 1;
  process.stderr.write(`[meter] cell=${runId} exit=${code} elapsed_ms=${elapsed}\n`);
  process.exit(code);
}

function cmdVerify(args) {
  const { positional } = parseFlags(args);
  if (!positional[0]) fail("usage: cell verify <run-id>");
  const meta = loadMeta(positional[0]);
  const { receipt, receiptPath } = verifyCell(meta);
  printReceipt(receipt, receiptPath);
  process.exit(receipt.passed ? 0 : 1);
}

function cmdDiff(args) {
  const { positional } = parseFlags(args);
  if (!positional[0]) fail("usage: cell diff <run-id>");
  const meta = loadMeta(positional[0]);
  const status = mustRun("git", ["-C", meta.workspace, "status", "--short"]).stdout;
  const diff = mustRun("git", ["-C", meta.workspace, "diff"]).stdout;
  process.stdout.write(status || "(clean)\n");
  if (diff) process.stdout.write(`\n${diff}`);
}

function cmdHillclimb(args) {
  const { flags, positional } = parseFlags(args);
  const specPath = positional[0];
  const metricName = flags.metric;
  const direction = flags.direction;
  const iterations = Number(flags.iterations);
  const candidateCmd = flags["candidate-cmd"];
  if (!specPath || typeof metricName !== "string" || !["min", "max"].includes(direction)) {
    fail("usage: cell hillclimb <cell.json> --metric <name> --direction <min|max> --iterations <N> --candidate-cmd <sh-cmd>");
  }
  if (!Number.isInteger(iterations) || iterations < 1) {
    fail("--iterations must be an integer >= 1");
  }
  if (typeof candidateCmd !== "string" || candidateCmd.trim().length === 0) {
    fail("--candidate-cmd is required");
  }

  const spec = parseSpec(specPath);
  const meta = startCell(spec, typeof flags["run-id"] === "string" ? flags["run-id"] : undefined);
  const logPath = path.join(CELLS_ROOT, meta.run_id, "hillclimb.jsonl");

  const base = verifyCell(meta);
  printReceipt(base.receipt, base.receiptPath);
  if (!base.receipt.passed || typeof base.receipt.metrics[metricName] !== "number") {
    fail(`baseline must pass and emit METRIC ${metricName}=<number>`);
  }

  let bestCommit = mustRun("git", ["-C", meta.workspace, "rev-parse", "HEAD"]).stdout.trim();
  let bestMetric = base.receipt.metrics[metricName];
  let bestReceipt = base.receiptPath;
  let kept = 0;
  let reverted = 0;
  const metaPath = path.join(CELLS_ROOT, meta.run_id, "meta.json");
  meta.best_receipt = bestReceipt;
  fs.writeFileSync(metaPath, `${JSON.stringify(meta, null, 2)}\n`, "utf8");
  fs.appendFileSync(
    logPath,
    `${JSON.stringify({ iter: 0, decision: "baseline", metric: bestMetric, commit: bestCommit })}\n`,
  );

  for (let i = 1; i <= iterations; i += 1) {
    const candRes = run("podman", [
      "exec",
      "-e",
      `CELL_ITERATION=${i}`,
      "-e",
      `CELL_BEST_METRIC=${bestMetric}`,
      "-e",
      "CELL_PROMPT=/cell/PROMPT.md",
      meta.container,
      "sh",
      "-lc",
      candidateCmd,
    ]);
    const step = verifyCell(meta);
    const val = step.receipt.metrics[metricName];
    const improved =
      candRes.status === 0 &&
      step.receipt.passed &&
      typeof val === "number" &&
      (direction === "min" ? val < bestMetric : val > bestMetric);

    let decision = "revert";
    if (improved) {
      mustRun("git", ["-C", meta.workspace, "add", "-A"]);
      const dirty = mustRun("git", ["-C", meta.workspace, "status", "--porcelain"]).stdout.trim();
      if (dirty.length > 0) {
        mustRun("git", ["-C", meta.workspace, "commit", "-m", `hillclimb iter ${i}: ${metricName}=${val}`]);
        bestCommit = mustRun("git", ["-C", meta.workspace, "rev-parse", "HEAD"]).stdout.trim();
      }
      bestMetric = val;
      bestReceipt = step.receiptPath;
      meta.best_receipt = bestReceipt;
      fs.writeFileSync(metaPath, `${JSON.stringify(meta, null, 2)}\n`, "utf8");
      kept += 1;
      decision = "keep";
    } else {
      mustRun("git", ["-C", meta.workspace, "reset", "--hard", bestCommit]);
      mustRun("git", ["-C", meta.workspace, "clean", "-fd"]);
      reverted += 1;
    }

    const row = {
      iter: i,
      decision,
      candidate_exit: candRes.status,
      verified: step.receipt.passed,
      metric: val ?? null,
      best_metric: bestMetric,
      commit: bestCommit,
      receipt: step.receiptPath,
    };
    fs.appendFileSync(logPath, `${JSON.stringify(row)}\n`);
    process.stdout.write(`iter ${i}/${iterations}: ${decision.toUpperCase()} ${metricName}=${val ?? "n/a"} (best=${bestMetric})\n`);
  }

  process.stdout.write(`hillclimb done: cell=${meta.run_id} best_${metricName}=${bestMetric} kept=${kept} reverted=${reverted} log=${logPath}\n`);
  if (flags.purge) {
    run("podman", ["rm", "-f", "-t", "1", meta.container]);
    fs.rmSync(path.join(CELLS_ROOT, meta.run_id), { recursive: true, force: true });
  }
}

function cmdDown(args) {
  const { flags, positional } = parseFlags(args);
  if (!positional[0]) fail("usage: cell down <run-id> [--purge]");
  const meta = loadMeta(positional[0]);
  run("podman", ["rm", "-f", meta.container]);
  if (flags.purge) {
    fs.rmSync(path.join(CELLS_ROOT, meta.run_id), { recursive: true, force: true });
    process.stdout.write(`purged ${meta.run_id}\n`);
  } else {
    process.stdout.write(`stopped ${meta.container} (workspace preserved at ${meta.workspace})\n`);
  }
}

function cmdLs() {
  if (!fs.existsSync(CELLS_ROOT)) {
    process.stdout.write("(no cells)\n");
    return;
  }
  const dirs = fs.readdirSync(CELLS_ROOT).sort();
  if (dirs.length === 0) {
    process.stdout.write("(no cells)\n");
    return;
  }
  for (const dir of dirs) {
    const metaPath = path.join(CELLS_ROOT, dir, "meta.json");
    if (!fs.existsSync(metaPath)) continue;
    const meta = JSON.parse(fs.readFileSync(metaPath, "utf8"));
    const ps = run("podman", ["inspect", "-f", "{{.State.Status}}", meta.container]);
    const state = ps.status === 0 ? ps.stdout.trim() : "stopped";
    process.stdout.write(
      `${meta.run_id}\tstate=${state}\tnet=${meta.spec.network}\tcpu=${meta.spec.resources.cpus}\tram=${meta.spec.resources.memory}\tworkspace=${meta.workspace}\n`,
    );
  }
}

function cmdSkillPack(args) {
  const { flags, positional } = parseFlags(args);
  const runId = positional[0];
  if (!runId) fail("usage: cell skill-pack <run-id> [--out <file.md>]");
  const meta = loadMeta(runId);
  const receiptsDir = path.join(CELLS_ROOT, runId, "receipts");
  const files = fs.readdirSync(receiptsDir).filter((f) => f.endsWith(".json")).sort();
  if (files.length === 0) fail(`no verify receipts found for ${runId}; run cell verify first`);
  const chosenPath =
    meta.best_receipt && fs.existsSync(meta.best_receipt)
      ? meta.best_receipt
      : path.join(receiptsDir, files[files.length - 1]);
  const latest = JSON.parse(fs.readFileSync(chosenPath, "utf8"));
  if (!latest.passed) fail(`latest receipt #${latest.seq} failed; refusing to extract skill from failing run`);
  const range = meta.base_commit ? `${meta.base_commit}..HEAD` : "HEAD~5..HEAD";
  const diffStat = mustRun("git", ["-C", meta.workspace, "log", "--stat", range]).stdout.trim() || "(no new commits)";
  const wtStatus = mustRun("git", ["-C", meta.workspace, "status", "--short"]).stdout.trim();
  const trajectory = wtStatus ? `${diffStat}\n\n${wtStatus}` : diffStat;
  const body = [
    `---`,
    `name: ${meta.spec.name}-verified`,
    `description: Task-scoped verified bundle extracted from ${runId} (receipt #${latest.seq}).`,
    `---`,
    ``,
    `# ${meta.spec.name}`,
    ``,
    `## Environment`,
    `- Image: ${meta.spec.image}`,
    `- Scoped paths: ${meta.spec.paths.length > 0 ? meta.spec.paths.join(", ") : "full repository"}`,
    `- Network: ${meta.spec.network}`,
    ``,
    `## Verifiable Spec`,
    ...meta.spec.checks.map((c) => `- ${c.name}: \`${c.cmd}\` (timeout=${c.timeout_sec}s)`),
    ``,
    `## Verified Metrics`,
    ...Object.entries(latest.metrics).map(([k, v]) => `- ${k}: ${v}`),
    ``,
    `## Trajectory Commits`,
    "```text",
    trajectory,
    "```",
    ``,
  ].join("\n");
  if (typeof flags.out === "string") {
    fs.writeFileSync(path.resolve(flags.out), body, "utf8");
    process.stdout.write(`wrote ${path.resolve(flags.out)}\n`);
  } else {
    process.stdout.write(body);
  }
}

const [subcmd, ...rest] = process.argv.slice(2);
switch (subcmd) {
  case "init":
    cmdInit(rest[0]);
    break;
  case "up":
    cmdUp(rest);
    break;
  case "exec":
    cmdExec(rest);
    break;
  case "verify":
    cmdVerify(rest);
    break;
  case "diff":
    cmdDiff(rest);
    break;
  case "hillclimb":
    cmdHillclimb(rest);
    break;
  case "skill-pack":
    cmdSkillPack(rest);
    break;
  case "down":
    cmdDown(rest);
    break;
  case "ls":
    cmdLs();
    break;
  default:
    process.stdout.write(
      "usage: cell <init|up|exec|verify|diff|hillclimb|skill-pack|down|ls> [args]\n",
    );
    process.exit(subcmd ? 1 : 0);
}
