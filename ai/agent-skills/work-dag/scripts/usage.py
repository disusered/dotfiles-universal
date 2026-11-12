#!/usr/bin/env python3
"""Measure what a worker session used, from the record the harness itself wrote.

A dispatcher that types token counts into `deliver` reports what it believes. This module reads
the session's own record instead:

  claude-code  a session transcript (`~/.claude/projects/<project>/<session>.jsonl`) or a
               subagent transcript (`.../<session>/subagents/agent-<id>.jsonl`)
  codex        a rollout file (`~/.codex/sessions/YYYY/MM/DD/rollout-...-<id>.jsonl`)
  agent-sdk    a JSON receipt carrying `usage` and `total_cost_usd` (council.py, `claude -p
               --output-format json`, or a work-dag review receipt)

`measure(ref)` takes a path, or a bare session or agent id that it looks up in those places. It
returns counts under one set of names, whatever the harness calls them, and says where they came
from. A record that cannot be read gives `usage_source: unknown`; unknown is never reported as
zero, and a cost is reported only when the record states one.

Usage: usage.py <path or id> [--harness claude-code|codex|agent-sdk]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HARNESSES = ("claude-code", "codex", "agent-sdk", "agy")
COUNTS = (
    "input_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "output_tokens",
    "reasoning_tokens",
)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _wall_ms(first: str | None, last: str | None) -> int | None:
    try:
        if not first or not last:
            return None
        a = datetime.fromisoformat(first.replace("Z", "+00:00"))
        b = datetime.fromisoformat(last.replace("Z", "+00:00"))
        return max(0, int((b - a).total_seconds() * 1000))
    except ValueError:
        return None


def _lines(path: Path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            raw = raw.strip()
            if not raw:
                continue
            try:
                doc = json.loads(raw)
            except json.JSONDecodeError:
                continue  # a torn line while the session is still writing
            if isinstance(doc, dict):
                yield doc


def resolve(ref: str) -> Path | None:
    """The record a reference names: a path, or an id looked up in the harness folders."""
    path = Path(ref).expanduser()
    if path.is_file():
        return path
    if "/" in ref or len(ref) < 8:
        return None
    home = Path.home()
    patterns = [
        (home / ".claude" / "projects", f"*/{ref}.jsonl"),
        (home / ".claude" / "projects", f"*/*/subagents/agent-{ref}.jsonl"),
        (home / ".codex" / "sessions", f"*/*/*/rollout-*{ref}.jsonl"),
    ]
    for base, pattern in patterns:
        if base.is_dir():
            found = sorted(base.glob(pattern))
            if found:
                return found[-1]
    return None


def claude_transcript(path: Path) -> dict[str, Any]:
    """Sum a Claude Code transcript. One API response is written once per content block, each
    line repeating the same message id and usage, so usage is counted once per message id."""
    by_message: dict[str, dict[str, Any]] = {}
    first = last = session = agent = None
    efforts: set[str] = set()
    for doc in _lines(path):
        stamp = doc.get("timestamp")
        if isinstance(stamp, str):
            first, last = first or stamp, stamp
        session = session or doc.get("sessionId")
        agent = agent or doc.get("agentId")
        if isinstance(doc.get("effort"), str):
            efforts.add(doc["effort"])
        message = doc.get("message")
        if doc.get("type") != "assistant" or not isinstance(message, dict):
            continue
        usage = message.get("usage")
        if not isinstance(usage, dict) or not message.get("id"):
            continue
        by_message[str(message["id"])] = {"model": message.get("model"), "usage": usage}
    if not by_message:
        return {"usage_source": "unknown", "error": "no assistant usage in the transcript"}
    models: dict[str, dict[str, int]] = {}
    for entry in by_message.values():
        usage = entry["usage"]
        details = usage.get("output_tokens_details")
        row = models.setdefault(str(entry["model"] or "unknown"), {c: 0 for c in COUNTS} | {"requests": 0})
        row["input_tokens"] += _int(usage.get("input_tokens"))
        row["cache_read_input_tokens"] += _int(usage.get("cache_read_input_tokens"))
        row["cache_creation_input_tokens"] += _int(usage.get("cache_creation_input_tokens"))
        row["output_tokens"] += _int(usage.get("output_tokens"))
        row["reasoning_tokens"] += _int(details.get("thinking_tokens")) if isinstance(details, dict) else 0
        row["requests"] += 1
    return {
        "usage_source": "transcript",
        "harness": "claude-code",
        "session_id": session,
        "agent_id": agent,
        "effort": sorted(efforts)[0] if len(efforts) == 1 else (sorted(efforts) or None),
        "models": models,
        "started_at": first,
        "ended_at": last,
    }


def codex_rollout(path: Path) -> dict[str, Any]:
    """Read a Codex rollout. Its `token_count` events carry running totals, so the last one is
    the session's usage. Codex counts cached input inside `input_tokens`; it is separated here."""
    session = model = effort = plan = first = last = None
    total: dict[str, Any] | None = None
    requests = 0
    for doc in _lines(path):
        stamp = doc.get("timestamp")
        if isinstance(stamp, str):
            first, last = first or stamp, stamp
        raw = doc.get("payload")
        payload: dict[str, Any] = raw if isinstance(raw, dict) else {}
        kind = doc.get("type")
        if kind == "session_meta":
            session = payload.get("id") or session
        elif kind == "turn_context":
            model = payload.get("model") or model
            effort = payload.get("effort") or effort
        elif kind == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info")
            if isinstance(info, dict) and isinstance(info.get("total_token_usage"), dict):
                total = info["total_token_usage"]
                requests += 1
            limits = payload.get("rate_limits")
            if isinstance(limits, dict):
                plan = limits.get("plan_type") or plan
    if total is None:
        return {"usage_source": "unknown", "error": "no token_count event in the rollout"}
    cached = _int(total.get("cached_input_tokens"))
    row = {
        "input_tokens": max(0, _int(total.get("input_tokens")) - cached),
        "cache_read_input_tokens": cached,
        "cache_creation_input_tokens": _int(total.get("cache_write_input_tokens")),
        "output_tokens": _int(total.get("output_tokens")),
        "reasoning_tokens": _int(total.get("reasoning_output_tokens")),
        "requests": requests,
    }
    return {
        "usage_source": "transcript",
        "harness": "codex",
        "session_id": session,
        "effort": effort,
        "models": {str(model or "unknown"): row},
        "started_at": first,
        "ended_at": last,
        "billing": f"subscription:{plan}" if plan else None,
    }


def sdk_receipt(doc: dict[str, Any]) -> dict[str, Any]:
    """Read a JSON result that states its own usage and cost: an Agent SDK or `claude -p` result,
    a council receipt, or a work-dag review receipt (whose result sits under `terminal`)."""
    terminal, launch = doc.get("terminal"), doc.get("launcher")
    body: dict[str, Any] = terminal if isinstance(terminal, dict) else doc
    usage = body.get("usage")
    if not isinstance(usage, dict) or not usage:
        return {"usage_source": "unknown", "error": "the receipt states no usage"}
    launcher: dict[str, Any] = launch if isinstance(launch, dict) else {}
    model_usage = body.get("model_usage") or body.get("modelUsage")
    model = doc.get("model") or launcher.get("model")
    if not model and isinstance(model_usage, dict) and model_usage:
        model = max(model_usage, key=lambda m: _int((model_usage[m] or {}).get("outputTokens")))
    details = usage.get("output_tokens_details")
    row = {
        "input_tokens": _int(usage.get("input_tokens")),
        "cache_read_input_tokens": _int(usage.get("cache_read_input_tokens")),
        "cache_creation_input_tokens": _int(usage.get("cache_creation_input_tokens")),
        "output_tokens": _int(usage.get("output_tokens")),
        "reasoning_tokens": _int(details.get("thinking_tokens")) if isinstance(details, dict) else 0,
        "requests": _int(body.get("num_turns")),
    }
    out: dict[str, Any] = {
        "usage_source": "receipt",
        "harness": doc.get("harness") or launcher.get("harness") or "agent-sdk",
        "session_id": body.get("session_id"),
        "effort": doc.get("effort") or launcher.get("effort"),
        "models": {str(model or "unknown"): row},
        "wall_ms": body.get("wall_ms") or body.get("duration_ms"),
    }
    cost = body.get("total_cost_usd")
    if isinstance(cost, (int, float)) and not isinstance(cost, bool):
        # A basis the record states is kept: a list-price estimate of a subscription session,
        # where nothing was charged, must not become a metered cost by being read here. With
        # none stated, the figure is the SDK's, which prices at list rates however the account
        # is billed.
        out["cost_usd"] = float(cost)
        out["cost_basis"] = str(body.get("cost_basis") or doc.get("cost_basis") or "sdk-list-price")
    return out


def measure(ref: str, harness: str | None = None) -> dict[str, Any]:
    """Usage of the session `ref` names, in one shape for every harness."""
    base: dict[str, Any] = {"ref": ref, "harness": harness}
    path = resolve(ref)
    if path is None:
        return {**base, "usage_source": "unknown", "error": "no session record found for this reference"}
    base["path"] = str(path)
    try:
        if path.suffix == ".json":
            doc = json.loads(path.read_text(encoding="utf-8"))
            found = sdk_receipt(doc) if isinstance(doc, dict) else {"usage_source": "unknown", "error": "not a JSON object"}
        else:
            head = next(_lines(path), {})
            found = codex_rollout(path) if head.get("type") == "session_meta" else claude_transcript(path)
    except OSError as exc:
        return {**base, "usage_source": "unknown", "error": type(exc).__name__}
    out = {**base, **{k: v for k, v in found.items() if v is not None}}
    out["harness"] = harness or found.get("harness")
    models = out.get("models") or {}
    if models:
        for name in COUNTS:
            out[name] = sum(row.get(name, 0) for row in models.values())
        out["requests"] = sum(row.get("requests", 0) for row in models.values())
        out["model"] = max(models, key=lambda m: models[m].get("output_tokens", 0))
    if "wall_ms" not in out:
        wall = _wall_ms(out.get("started_at"), out.get("ended_at"))
        if wall is not None:
            out["wall_ms"] = wall
    out.setdefault("cost_basis", "not-stated")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ref")
    parser.add_argument("--harness", choices=HARNESSES)
    args = parser.parse_args()
    result = measure(args.ref, args.harness)
    print(json.dumps(result, indent=2))
    return 0 if result.get("usage_source") != "unknown" else 1


if __name__ == "__main__":
    sys.exit(main())
