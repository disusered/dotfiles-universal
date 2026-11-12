#!/usr/bin/env python3
"""Metered One-Liner Research Agent & Blind Council Runner for work-dag.

Implements two modes on top of `claude-agent-sdk` (`00_The_one_liner_research_agent` pattern):
  1. `research`: single-agent grounded research with WebSearch/WebFetch, hard turn/USD caps,
     automated URL reachability + citation-coverage check, and `.receipts/<slug>.json`.
  2. `critique`: blind adversarial spec or feature-block diff review (`claude-fable-5-2` by default)
     with read-only file tools (`Read`, `Grep`, `Glob`), hard turn/USD caps, and `.receipts/<slug>.json`.

Credentials:
  Loads `ANTHROPIC_API_KEY` in-memory from `os.environ` or 1Password (`Iteramind` vault,
  item `vyh5rjegvwvutcmt62zazn4de4` / `mvp-builder-nov-2026`) and runs with an isolated
  ephemeral `CLAUDE_CONFIG_DIR` so interactive `~/.claude` OAuth and hooks are never touched.
  Never prints or logs secret values.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_OP_VAULT = "Iteramind"
DEFAULT_OP_ITEM = "vyh5rjegvwvutcmt62zazn4de4"  # mvp-builder-nov-2026
URL_RE = re.compile(r"https?://[^\s)\]\"'>]+")


def load_api_key_in_memory(vault: str, item_id: str) -> tuple[str, str]:
    env_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if env_key:
        return env_key, "env:ANTHROPIC_API_KEY"
    raw = subprocess.check_output(
        ["op", "item", "get", item_id, "--vault", vault, "--format", "json"],
        text=True,
        stdin=subprocess.DEVNULL,
    )
    doc = json.loads(raw)
    title = doc.get("title", item_id)
    for field in doc.get("fields", []):
        if field.get("id") == "credential" or field.get("label") == "credential":
            val = (field.get("value") or "").strip()
            if val:
                return val, f"op://{vault}/{title}"
    raise RuntimeError(f"No credential field found in 1Password item {item_id} (vault {vault})")


def check_url(url: str, timeout: float = 8.0) -> dict[str, Any]:
    cleaned = url.rstrip(".,;:!?")
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(
                cleaned,
                method=method,
                headers={"User-Agent": "work-dag-council/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return {"url": cleaned, "ok": resp.status < 400, "status": resp.status}
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in {403, 405}:
                continue
            # 401/403 on anti-bot docs sites still proves domain/route exists vs 404/DNS fail
            return {
                "url": cleaned,
                "ok": exc.code in {200, 401, 403, 429},
                "status": exc.code,
            }
        except Exception as exc:
            last_err = f"{type(exc).__name__}"
    return {"url": cleaned, "ok": False, "status": None, "error": last_err}


def evaluate_citations(markdown_text: str, max_urls: int = 20) -> dict[str, Any]:
    urls = list(dict.fromkeys(u.rstrip(".,;:!?") for u in URL_RE.findall(markdown_text)))
    checked = [check_url(u) for u in urls[:max_urls]]
    bullet_lines = [
        line.strip()
        for line in markdown_text.splitlines()
        if re.match(r"^([-*]|\d+\.)\s+\S", line.strip()) and len(line.strip()) > 40
    ]
    cited_bullets = [
        b for b in bullet_lines if ("http://" in b or "https://" in b or "[" in b)
    ]
    return {
        "unique_urls": len(urls),
        "checked_urls": len(checked),
        "reachable_urls": sum(1 for c in checked if c.get("ok")),
        "unreachable": [c for c in checked if not c.get("ok")],
        "substantive_bullets": len(bullet_lines),
        "bullets_with_citation_marker": len(cited_bullets),
        "bullet_citation_ratio": round(len(cited_bullets) / len(bullet_lines), 3)
        if bullet_lines
        else 1.0,
    }


def serialize_model_usage(model_usage: Any) -> dict[str, Any]:
    if not model_usage or not isinstance(model_usage, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in model_usage.items():
        if hasattr(v, "__dict__"):
            out[k] = {fk: fv for fk, fv in vars(v).items() if not fk.startswith("_")}
        elif isinstance(v, dict):
            out[k] = v
        else:
            out[k] = str(v)
    return out


async def run_sdk_query(
    prompt: str,
    *,
    model: str,
    tools: list[str],
    max_turns: int,
    max_budget_usd: float,
    effort: str,
    cwd: Path,
    api_key: str,
    system_prompt: str | None = None,
    add_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock, query

    with tempfile.TemporaryDirectory(prefix="council-claude-cfg-") as isolated_cfg:
        env = {
            "ANTHROPIC_API_KEY": api_key,
            "CLAUDE_CONFIG_DIR": isolated_cfg,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
        options = ClaudeAgentOptions(
            model=model,
            tools=tools,
            allowed_tools=tools,
            permission_mode="bypassPermissions",
            setting_sources=[],
            max_turns=max_turns,
            max_budget_usd=max_budget_usd,
            effort=effort,  # type: ignore[arg-type]
            cwd=str(cwd),
            add_dirs=[str(d) for d in (add_dirs or [])],
            env=env,
            system_prompt=system_prompt,
        )
        text_chunks: list[str] = []
        result_meta: dict[str, Any] = {}
        caught_error: str | None = None
        t0 = time.monotonic()
        try:
            async for message in query(prompt=prompt, options=options):
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock) and block.text:
                            text_chunks.append(block.text)
                elif isinstance(message, ResultMessage):
                    result_meta = {
                        "subtype": message.subtype,
                        "is_error": message.is_error,
                        "stop_reason": message.stop_reason,
                        "terminal_reason": getattr(message, "terminal_reason", None),
                        "num_turns": message.num_turns,
                        "duration_ms": message.duration_ms,
                        "duration_api_ms": message.duration_api_ms,
                        "total_cost_usd": message.total_cost_usd,
                        "usage": message.usage or {},
                        "model_usage": serialize_model_usage(message.model_usage),
                        "session_id": message.session_id,
                        "result": message.result,
                        "errors": message.errors or [],
                    }
        except Exception as exc:
            caught_error = f"{type(exc).__name__}: {exc}"
            result_meta.setdefault("is_error", True)
            result_meta.setdefault("errors", []).append(caught_error)
        wall_ms = int((time.monotonic() - t0) * 1000)
        final_text = (result_meta.get("result") or "\n\n".join(text_chunks)).strip()
        return {"text": final_text, "meta": result_meta, "wall_ms": wall_ms, "caught_error": caught_error}


REVIEW_TOOLS = ["Read", "Grep", "Glob"]


def terminal_failure(run: Any) -> str | None:
    """Why a run is not an actual successful terminal result; None when it is one.

    Absent metadata is a failure: nothing here defaults to success.
    """
    if not isinstance(run, dict):
        return "the launcher returned no result"
    if run.get("timed_out"):
        return "the reviewer timed out"
    if run.get("caught_error"):
        return f"execution failed: {run['caught_error']}"
    meta = run.get("meta")
    if not isinstance(meta, dict) or "subtype" not in meta:
        return "no terminal result message was received"
    if meta.get("subtype") != "success":
        return f"terminal result subtype is {meta.get('subtype')!r}"
    if meta.get("is_error") is not False:
        return "the terminal result is flagged as an error"
    if meta.get("terminal_reason") not in (None, "completed"):
        return f"the session ended with terminal reason {meta.get('terminal_reason')!r}"
    if not meta.get("session_id"):
        return "the terminal result names no session"
    if not str(run.get("text") or "").strip():
        return "the session returned no output"
    return None


REVIEW_HARNESSES = ("claude-code", "codex", "agent-sdk")


def _run_cli(argv: list[str], *, stdin: str, cwd: str | Path, timeout_s: float, env: dict[str, str]) -> dict[str, Any]:
    """Run one non-interactive CLI session: (stdout, stderr, returncode, wall_ms, timed_out)."""
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            argv, input=stdin, capture_output=True, text=True, cwd=str(cwd), timeout=timeout_s, env=env
        )
        out, err, code, timed_out = proc.stdout, proc.stderr, proc.returncode, False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err, code, timed_out = "", None, True
    except OSError as exc:
        return {"stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "code": None, "wall_ms": 0, "timed_out": False}
    return {
        "stdout": out,
        "stderr": err,
        "code": code,
        "wall_ms": int((time.monotonic() - t0) * 1000),
        "timed_out": timed_out,
    }


def _subscription_env() -> dict[str, str]:
    """The caller's environment without API keys, so a CLI session bills the signed-in plan."""
    return {k: v for k, v in os.environ.items() if k not in {"ANTHROPIC_API_KEY", "OPENAI_API_KEY"}}


def launch_review_claude_code(
    *, prompt: str, system_prompt: str, model: str, effort: str, max_budget_usd: float,
    timeout_s: float, cwd: str | Path, add_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """One read-only review in Claude Code's print mode, on the signed-in subscription.

    `--safe-mode` drops the user's CLAUDE.md, skills, hooks, plugins and MCP servers, and
    `--restricted` removes the tools that run code and confines the file tools to the given
    directories, so the reviewer sees the work and its criteria and nothing of the dispatcher's
    setup. Print mode has no turn limit: the budget and the wall clock bound the session.
    """
    argv = [
        "claude", "-p", "--safe-mode", "--restricted", "--strict-mcp-config",
        "--disable-slash-commands", "--permission-prompts", "none",
        "--tools", ",".join(REVIEW_TOOLS), "--output-format", "json",
        "--model", model, "--effort", effort, "--max-budget-usd", str(max_budget_usd),
        "--system-prompt", system_prompt,
    ]
    for extra in add_dirs or []:
        argv += ["--add-dir", extra]
    ran = _run_cli(argv, stdin=prompt, cwd=cwd, timeout_s=timeout_s, env=_subscription_env())
    base: dict[str, Any] = {
        "text": "", "meta": {}, "wall_ms": ran["wall_ms"], "caught_error": None,
        "timed_out": ran["timed_out"], "tools": list(REVIEW_TOOLS),
        "credential_ref": "claude-code:signed-in-account", "harness": "claude-code",
    }
    if ran["timed_out"]:
        return base
    try:
        doc = json.loads(ran["stdout"])
        if isinstance(doc, list):  # some versions print the event list; the result is last
            doc = next(d for d in reversed(doc) if isinstance(d, dict) and d.get("type") == "result")
        if not isinstance(doc, dict):
            raise ValueError("not a result object")
    except (ValueError, StopIteration):
        tail = (ran["stderr"] or ran["stdout"] or "").strip()[-400:]
        return {**base, "caught_error": f"claude exited {ran['code']} without a JSON result: {tail}"}
    meta = {
        "subtype": doc.get("subtype"),
        "is_error": doc.get("is_error"),
        "stop_reason": doc.get("stop_reason"),
        "terminal_reason": doc.get("terminal_reason"),
        "num_turns": doc.get("num_turns"),
        "duration_ms": doc.get("duration_ms"),
        "duration_api_ms": doc.get("duration_api_ms"),
        "total_cost_usd": doc.get("total_cost_usd"),
        "usage": doc.get("usage") or {},
        "model_usage": doc.get("modelUsage") or doc.get("model_usage") or {},
        "session_id": doc.get("session_id"),
        "result": doc.get("result"),
        "errors": doc.get("errors") or [],
        # The CLI prices a subscription session at list rates; nothing was charged per token.
        "cost_basis": "list-price-estimate-on-subscription",
    }
    return {**base, "text": str(doc.get("result") or "").strip(), "meta": meta}


def launch_review_codex(
    *, prompt: str, system_prompt: str, model: str | None, effort: str, timeout_s: float,
    cwd: str | Path,
) -> dict[str, Any]:
    """One read-only review in `codex exec`, on the signed-in ChatGPT plan: a reviewer from a
    different model family than a Claude builder.

    This reviewer is less confined than the Claude Code one. Codex's read-only sandbox stops it
    changing anything, and it still has a shell: it can run commands that only read, and it can
    read any file the account can read, not only the folders under review. The engine tells it
    which files to read and cannot stop it reading others."""
    with tempfile.TemporaryDirectory(prefix="council-codex-") as tmp:
        last = Path(tmp) / "last-message.md"
        reasoning = "xhigh" if effort == "max" else effort
        argv = [
            "codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--json",
            "-C", str(cwd), "-o", str(last),
            "-c", f'model_reasoning_effort="{reasoning}"',
        ]
        if model:
            argv += ["-m", model]
        argv.append("-")
        ran = _run_cli(
            argv, stdin=f"{system_prompt}\n\n{prompt}", cwd=cwd, timeout_s=timeout_s, env=_subscription_env()
        )
        text = last.read_text(encoding="utf-8").strip() if last.is_file() else ""
    base: dict[str, Any] = {
        "text": text, "meta": {}, "wall_ms": ran["wall_ms"], "caught_error": None,
        "timed_out": ran["timed_out"], "tools": ["codex sandbox: read-only"],
        "credential_ref": "codex:signed-in-account", "harness": "codex",
    }
    if ran["timed_out"]:
        return base
    session, turns, failed = None, 0, None
    usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    for raw in ran["stdout"].splitlines():
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "thread.started":
            session = event.get("thread_id") or session
        elif kind == "turn.completed":
            turns += 1
            used = event.get("usage") or {}
            cached = int(used.get("cached_input_tokens") or 0)
            usage["input_tokens"] += max(0, int(used.get("input_tokens") or 0) - cached)
            usage["cache_read_input_tokens"] += cached
            usage["output_tokens"] += int(used.get("output_tokens") or 0)
        elif kind in {"turn.failed", "error"}:
            failed = json.dumps(event.get("error") or event.get("message") or event)[:300]
    if ran["code"] != 0 or failed:
        tail = failed or (ran["stderr"] or "").strip()[-400:]
        return {**base, "caught_error": f"codex exited {ran['code']}: {tail}"}
    meta = {
        "subtype": "success",
        "is_error": False,
        "terminal_reason": "completed",
        "num_turns": turns,
        "duration_ms": ran["wall_ms"],
        "total_cost_usd": None,
        "usage": usage,
        "model_usage": {},
        "session_id": session,
        "result": text,
        "errors": [],
        "cost_basis": "subscription",
    }
    # The event stream does not name the model Codex chose; its rollout file does.
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import usage as session_usage

        measured = session_usage.measure(str(session), "codex") if session else {}
        if measured.get("usage_source") == "transcript":
            meta["model"] = measured.get("model")
            meta["usage"] = {**usage, **{k: measured[k] for k in session_usage.COUNTS if k in measured}}
    except Exception:
        pass
    return {**base, "meta": meta}


def launch_review(
    *,
    prompt: str,
    system_prompt: str,
    model: str,
    effort: str,
    max_turns: int,
    max_budget_usd: float,
    timeout_s: float,
    cwd: str | Path,
    add_dirs: list[str] | None = None,
    harness: str = "agent-sdk",
    op_vault: str = DEFAULT_OP_VAULT,
    op_item: str = DEFAULT_OP_ITEM,
) -> dict[str, Any]:
    """Launch one read-only review session for work-dag's `review-gate`.

    `harness` picks what runs it: `claude-code` and `codex` are the CLIs on their signed-in
    subscriptions; `agent-sdk` is the Agent SDK on a metered API key from 1Password. Tools are
    fixed here, not chosen by the caller. Failures come back as data (`caught_error`,
    `timed_out`, missing `meta`) for `terminal_failure` to refuse; nothing raises.
    """
    if harness == "claude-code":
        return launch_review_claude_code(
            prompt=prompt, system_prompt=system_prompt, model=model, effort=effort,
            max_budget_usd=max_budget_usd, timeout_s=timeout_s, cwd=cwd, add_dirs=add_dirs,
        )
    if harness == "codex":
        return launch_review_codex(
            prompt=prompt, system_prompt=system_prompt,
            # A Claude model id, or the placeholder for "whatever Codex is configured to use",
            # means: let Codex pick its own model.
            model=None if (model.startswith("claude") or model == "codex-default") else model,
            effort=effort, timeout_s=timeout_s, cwd=cwd,
        )
    base: dict[str, Any] = {
        "text": "",
        "meta": {},
        "wall_ms": 0,
        "caught_error": None,
        "timed_out": False,
        "tools": list(REVIEW_TOOLS),
        "credential_ref": None,
        "harness": "agent-sdk",
    }
    try:
        api_key, base["credential_ref"] = load_api_key_in_memory(op_vault, op_item)
    except Exception as exc:
        return {**base, "caught_error": f"credential unavailable ({type(exc).__name__})"}
    t0 = time.monotonic()
    try:
        run = asyncio.run(
            asyncio.wait_for(
                run_sdk_query(
                    prompt,
                    model=model,
                    tools=list(REVIEW_TOOLS),
                    max_turns=max_turns,
                    max_budget_usd=max_budget_usd,
                    effort=effort,
                    cwd=Path(cwd),
                    api_key=api_key,
                    system_prompt=system_prompt,
                    add_dirs=[Path(d) for d in add_dirs or []],
                ),
                timeout=timeout_s,
            )
        )
    except (asyncio.TimeoutError, TimeoutError):
        return {**base, "timed_out": True, "wall_ms": int((time.monotonic() - t0) * 1000)}
    except Exception as exc:
        return {
            **base,
            "caught_error": f"{type(exc).__name__}: {exc}",
            "wall_ms": int((time.monotonic() - t0) * 1000),
        }
    return {**base, **run}


def git_head_rev(cwd: Path) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            text=True,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)

    p_res = sub.add_parser("research", help="One-liner SDK research agent with WebSearch + receipt")
    p_res.add_argument("--slug", required=True, help="Receipt & output slug")
    p_res.add_argument("--question", required=True, help="Research question")
    p_res.add_argument("--model", default="claude-opus-5-5", help="Anthropic model ID")
    p_res.add_argument("--effort", default="medium", choices=["low", "medium", "high", "max"])
    p_res.add_argument("--max-turns", type=int, default=6)
    p_res.add_argument("--max-budget-usd", type=float, default=2.00)
    p_res.add_argument("--out-dir", type=Path, required=True)
    p_res.add_argument("--op-vault", default=DEFAULT_OP_VAULT)
    p_res.add_argument("--op-item", default=DEFAULT_OP_ITEM)
    p_res.add_argument("--no-web", action="store_true", help="Disable WebSearch (smoke test)")

    p_crit = sub.add_parser("critique", help="Blind adversarial critique over spec or block diff")
    p_crit.add_argument("--slug", required=True, help="Receipt & output slug")
    p_crit.add_argument("--prompt", required=True, help="Critique instructions")
    p_crit.add_argument("--target", type=Path, action="append", default=[], help="Files/dirs to inspect")
    p_crit.add_argument("--model", default="claude-fable-5-2", help="Council model ID")
    p_crit.add_argument("--effort", default="high", choices=["low", "medium", "high", "max"])
    p_crit.add_argument("--max-turns", type=int, default=8)
    p_crit.add_argument("--max-budget-usd", type=float, default=3.00)
    p_crit.add_argument("--out-dir", type=Path, required=True)
    p_crit.add_argument("--cwd", type=Path, default=Path.cwd())
    p_crit.add_argument("--op-vault", default=DEFAULT_OP_VAULT)
    p_crit.add_argument("--op-item", default=DEFAULT_OP_ITEM)

    args = parser.parse_args()
    out_dir: Path = args.out_dir.resolve()
    receipts_dir = out_dir / ".receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)

    api_key, key_source = load_api_key_in_memory(args.op_vault, args.op_item)

    if args.mode == "research":
        tools = [] if args.no_web else ["WebSearch", "WebFetch"]
        sys_prompt = (
            "You are a primary-source technical researcher. Perform at most 2-3 targeted "
            "WebSearch/WebFetch rounds (calling multiple searches in parallel in a single turn), "
            "then immediately write your complete cited Markdown report so you finish well before "
            f"turn {args.max_turns}. Every factual claim, API constraint, pricing figure, or "
            "architectural comparison MUST include an inline Markdown link [Source Title](https://...) "
            "to the primary documentation or official source you verified. Explicitly label anything "
            "unverified as UNKNOWN rather than guessing. Be concise and high-signal."
        )
        cwd = out_dir
        run_res = asyncio.run(
            run_sdk_query(
                args.question,
                model=args.model,
                tools=tools,
                max_turns=args.max_turns,
                max_budget_usd=args.max_budget_usd,
                effort=args.effort,
                cwd=cwd,
                api_key=api_key,
                system_prompt=sys_prompt,
            )
        )
        citations = evaluate_citations(run_res["text"]) if not args.no_web else {}
    else:
        targets = [t.resolve() for t in args.target]
        add_dirs = sorted({t if t.is_dir() else t.parent for t in targets})
        target_list = "\n".join(f"- {t}" for t in targets)
        full_prompt = (
            f"{args.prompt}\n\n"
            f"Target files/directories to inspect directly with Read/Grep/Glob:\n{target_list}\n\n"
            "Return structured Markdown with:\n"
            "1. Blocking defects / missing edge cases / parallel write or contract hazards (cite exact file & line or REQ/GAP ID).\n"
            "2. Concrete fixes or pushback verdicts (`PASS` vs `PUSHBACK <id>: <reason>`).\n"
            "3. Token/scope compression opportunities (what to cut or simplify)."
        )
        sys_prompt = (
            "You are an adversarial staff-level engineering reviewer in a blind council pass. "
            "Do not praise. Verify claims against actual files using Read/Grep/Glob. Surface only "
            "concrete, actionable defects, invariant gaps, and simplification wins."
        )
        cwd = args.cwd.resolve()
        run_res = asyncio.run(
            run_sdk_query(
                full_prompt,
                model=args.model,
                tools=["Read", "Grep", "Glob"],
                max_turns=args.max_turns,
                max_budget_usd=args.max_budget_usd,
                effort=args.effort,
                cwd=cwd,
                api_key=api_key,
                system_prompt=sys_prompt,
                add_dirs=add_dirs,
            )
        )
        citations = {}

    md_path = out_dir / f"{args.slug}.md"
    md_path.write_text(run_res["text"] + "\n", encoding="utf-8")

    meta = run_res["meta"]
    failure = terminal_failure(run_res)
    receipt = {
        "subtype": meta.get("subtype"),
        "session_id": meta.get("session_id"),
        "sdk_is_error": meta.get("is_error"),
        "terminal_failure": failure,
        "errors": meta.get("errors", []),
        "caught_error": run_res.get("caught_error"),
        "schema": "work-dag.council-receipt.v1",
        "slug": args.slug,
        "mode": args.mode,
        "model": args.model,
        "credential_ref": key_source,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repo_rev": git_head_rev(cwd),
        "max_turns": args.max_turns,
        "max_budget_usd": args.max_budget_usd,
        "num_turns": meta.get("num_turns"),
        "duration_ms": meta.get("duration_ms"),
        "wall_ms": run_res["wall_ms"],
        "total_cost_usd": meta.get("total_cost_usd"),
        "usage": meta.get("usage", {}),
        "model_usage": meta.get("model_usage", {}),
        # An error unless a successful terminal result was actually received.
        "is_error": failure is not None,
        "stop_reason": meta.get("stop_reason"),
        "terminal_reason": meta.get("terminal_reason"),
        "output_markdown": str(md_path),
        "citation_audit": citations,
    }
    receipt_path = receipts_dir / f"{args.slug}.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary = {
        "slug": args.slug,
        "mode": args.mode,
        "model": args.model,
        "num_turns": receipt["num_turns"],
        "total_cost_usd": receipt["total_cost_usd"],
        "usage": receipt["usage"],
        "citation_audit": citations,
        "output_markdown": str(md_path),
        "receipt_path": str(receipt_path),
        "is_error": receipt["is_error"],
    }
    print(json.dumps(summary, indent=2))
    return 1 if receipt["is_error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
