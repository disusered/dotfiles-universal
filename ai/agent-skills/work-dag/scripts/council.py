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
    op_vault: str = DEFAULT_OP_VAULT,
    op_item: str = DEFAULT_OP_ITEM,
) -> dict[str, Any]:
    """Launch one read-only review session for work-dag's `review-gate`.

    Tools are fixed here, not chosen by the caller. Failures come back as data (`caught_error`,
    `timed_out`, missing `meta`) for `terminal_failure` to refuse; nothing raises.
    """
    base: dict[str, Any] = {
        "text": "",
        "meta": {},
        "wall_ms": 0,
        "caught_error": None,
        "timed_out": False,
        "tools": list(REVIEW_TOOLS),
        "credential_ref": None,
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
