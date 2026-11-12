#!/usr/bin/env python3
"""MCP server (stdio) over dag.py v2, so an orchestrator can run a work DAG unattended.

Every tool takes `plan`: the absolute path to a plan.yaml. Messages are newline-delimited
JSON-RPC 2.0, per the MCP stdio transport.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dag  # noqa: E402
import portal_export  # noqa: E402

_DASHBOARD_STARTED = False


def ensure_dashboard(plan_path: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    global _DASHBOARD_STARTED
    if os.environ.get("DAG_VERIFYING"):
        return
    dag.write_static_dashboard(plan_path)
    if _DASHBOARD_STARTED:
        return
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        if sock.connect_ex((host, port)) == 0:
            _DASHBOARD_STARTED = True
            return
    try:
        import dashboard

        state = dashboard.State(plan_path.resolve(), 5.0)
        threading.Thread(target=state.refresh_forever, daemon=True).start()
        server = ThreadingHTTPServer((host, port), dashboard.make_handler(state))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        _DASHBOARD_STARTED = True
    except Exception:
        pass


SERVER = {"name": "work-dag", "version": "0.3.0"}
PLAN = {"type": "string", "description": "Absolute path to the plan.yaml"}
NODE = {"type": "string", "description": "Node id"}
TOKEN = {"type": "string", "description": "The attempt token returned by claim"}


def tool(name, description, props=None, required=None):
    props = {"plan": PLAN, **(props or {})}
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": props,
            "required": ["plan", *(required or [])],
        },
    }


TOOLS = [
    tool("check", "Validate the graph. Hard failures must be fixed before running it."),
    tool(
        "ready",
        "The dispatch list: nodes not done, whose local and plan:// predecessors are done "
        "and that nobody has claimed. Says 'finished' when every sink is done.",
    ),
    tool(
        "show",
        "Every node in dependency order with its state (done, review, claimed, ready, blocked), "
        "rounds/pushbacks, and the critical path to each sink.",
    ),
    tool(
        "brief",
        "A self-contained brief (including 1-hop contracts.yaml slice) for one node.",
        {"id": NODE},
        ["id"],
    ),
    tool(
        "claim",
        "Record that an agent is working on a ready node. Returns a one-time attempt token that "
        "deliver, release and pushback require. Gate nodes are refused: use review_gate.",
        {"id": NODE, "agent": {"type": "string", "description": "A label for who is working on it"}},
        ["id", "agent"],
    ),
    tool(
        "deliver",
        "The live claim hands in a node's deliverable: a link (file path or URL) that opens the "
        "work itself. A task or question also needs the worker's handoff file, which `brief` "
        "describes: by default handoffs/<node>.<attempt>.md in the plan folder, with the "
        "sections Result, Evidence, Decisions, Open and Next. Needs the claim's token; a "
        "released, replaced or already delivered attempt is refused. Gate nodes are refused. "
        "Pass `session` so usage is measured from the worker's own record.",
        {
            "id": NODE,
            "link": {"type": "string", "description": "Path or URL of the deliverable itself"},
            "token": TOKEN,
            "note": {"type": "string", "description": "One line on what was produced"},
            "handoff": {
                "type": "string",
                "description": "Path of the handoff file, when it is not at the default path",
            },
            "session": {
                "type": "string",
                "description": "The worker session's transcript path, receipt path, or session "
                "or subagent id; the engine reads usage from it",
            },
            "harness": {
                "type": "string",
                "description": "What ran the work: claude-code, codex, agy or agent-sdk",
            },
            "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max"]},
            "agent": {"type": "string", "description": "Optional label; it is not an identity"},
            "model": {"type": "string", "description": "Optional model identifier"},
            "tokens": {
                "type": "integer",
                "description": "Total tokens as the dispatcher counted them; prefer `session`",
            },
            "cost_usd": {
                "type": "number",
                "description": "Cost in USD as the dispatcher counted it; prefer `session`",
            },
        },
        ["id", "link", "token"],
    ),
    tool(
        "review_gate",
        "Complete a gate through a launched review. The engine derives the inputs, launches a "
        "read-only reviewer, keeps its receipt, and delivers the gate only on a successful run "
        "with a well-formed pass while its claim and inputs are unchanged. Findings stay open; a "
        "failed, timed-out, malformed or stale review is incomplete. Blocks until the reviewer "
        "ends (minutes): raise the client's tool timeout or run `dag.py <plan> review-gate <id>`.",
        {
            "id": NODE,
            "harness": {
                "type": "string",
                "enum": ["claude-code", "codex", "agent-sdk"],
                "description": "What runs the reviewer. claude-code (default) and codex use "
                "their signed-in subscriptions; codex is a different model family from a Claude "
                "builder. agent-sdk uses a metered API key.",
            },
            "model": {"type": "string", "description": "Optional reviewer model id"},
            "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max"]},
            "max_turns": {"type": "integer"},
            "max_budget_usd": {"type": "number"},
            "timeout_s": {"type": "number", "description": "Wall-clock limit in seconds"},
        },
        ["id"],
    ),
    tool(
        "pushback",
        "A downstream node cannot build on an ancestor's deliverable. Reopens the target ancestor, "
        "cascades pushbacks to delivered intermediate nodes, and releases active downstream claims. "
        "Needs the token of the live claim on `by`; when `by` is a gate it instead needs an open "
        "finding of that gate that covers the target while the target's work is as reviewed. A "
        "finding on the block as a whole reopens each node it reviewed, one call per node; a "
        "node delivered changed since, or added later, is refused.",
        {
            "id": {"type": "string", "description": "The ancestor node being sent back"},
            "by": {"type": "string", "description": "The downstream node that cannot continue"},
            "reason": {"type": "string", "description": "What is missing or wrong"},
            "token": TOKEN,
        },
        ["id", "by", "reason"],
    ),
    tool(
        "release",
        "Give a claimed node back undelivered, with a note on why. The holder passes its token; a "
        "dispatcher recovering a claim whose holder is gone passes the live attempt id from show.",
        {
            "id": NODE,
            "note": {"type": "string"},
            "token": TOKEN,
            "attempt": {"type": "string", "description": "Live attempt id, for recovery only"},
        },
        ["id"],
    ),
    tool(
        "review",
        "Outcomes delivered and waiting for the owner's verdict, with their links and delivery "
        "attempts. Accepting or sending back is the owner's alone, on the CLI, and is not "
        "available here.",
    ),
    tool(
        "add",
        "Add work found along the way as a new node.",
        {
            "id": NODE,
            "title": {"type": "string"},
            "done_when": {"type": "string", "description": "Checkable statement of done"},
            "verify": {
                "type": "string",
                "description": "Optional check run in the plan folder; exit 0 means it passes",
            },
            "kind": {"type": "string", "enum": sorted(dag.KINDS)},
            "owner": {"type": "string", "description": "Required for input and decision"},
            "brief": {"type": "string", "description": "Context the builder needs"},
            "subplan": {"type": "string", "description": "Sibling plan slug when kind is subplan"},
            "files": {"type": "array", "items": {"type": "string"}},
            "implements": {"type": "array", "items": {"type": "string"}},
            "contracts": {"type": "array", "items": {"type": "string"}},
            "after": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Local node ids or plan://<slug>#<node> refs that must be done first",
            },
            "before": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Existing local nodes that must now wait for this one",
            },
        },
        ["id", "title", "done_when"],
    ),
    tool(
        "export_artifact",
        "Export the DAG as a declarative Brain Portal portal.artifact.v1 JSON document.",
        {
            "slug": {"type": "string", "description": "Optional normalized artifact slug"},
            "output": {"type": "string", "description": "Optional output file path"},
        },
    ),
]


def call(name: str, args: dict) -> tuple[int, str]:
    dag.clear_plan_cache()
    path = Path(args["plan"])
    if not path.is_file():
        return 1, f"no plan at {path}"
    ensure_dashboard(path)
    if name == "add":
        return dag.do_add(path, args["id"], args)
    plan = dag.Plan(path)
    if name != "check":
        hard = plan.structural()
        if hard:
            return 1, "the graph has hard failures; run check\n" + "\n".join(hard)
        if args.get("id") and args["id"] not in plan.nodes:
            return 1, f"unknown node {args['id']!r}"
    if name == "check":
        return dag.do_check(plan)
    if name == "ready":
        return dag.do_ready(plan)
    if name == "show":
        return dag.do_show(plan)
    if name == "brief":
        return dag.do_brief(plan, args["id"])
    if name == "claim":
        return dag.do_claim(plan, args["id"], args.get("agent") or "unknown")
    if name == "deliver":
        return dag.do_deliver(
            plan,
            args["id"],
            args["link"],
            args.get("note"),
            token=args.get("token"),
            agent=args.get("agent"),
            model=args.get("model"),
            tokens=args.get("tokens"),
            cost_usd=args.get("cost_usd"),
            handoff=args.get("handoff"),
            session=args.get("session"),
            harness=args.get("harness"),
            effort=args.get("effort"),
        )
    if name == "review_gate":
        return dag.do_review_gate(
            plan,
            args["id"],
            model=args.get("model"),
            effort=args.get("effort"),
            max_turns=args.get("max_turns"),
            max_budget_usd=args.get("max_budget_usd"),
            timeout_s=args.get("timeout_s"),
            harness=args.get("harness"),
        )
    if name == "pushback":
        if args.get("by") not in plan.nodes:
            return 1, f"unknown node {args.get('by')!r}"
        return dag.do_pushback(plan, args["id"], args["by"], args["reason"], args.get("token"))
    if name == "release":
        return dag.do_release(
            plan, args["id"], args.get("note"), token=args.get("token"), attempt=args.get("attempt")
        )
    if name == "review":
        return dag.do_review(plan)
    if name == "export_artifact":
        out = Path(args["output"]) if args.get("output") else None
        return portal_export.do_export_artifact(plan, slug=args.get("slug"), output=out)
    return 1, f"unknown tool {name!r}"


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    mid = msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        result = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": SERVER}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        try:
            code, text = call(params.get("name", ""), params.get("arguments") or {})
        except Exception as exc:
            code, text = 1, f"{type(exc).__name__}: {exc}"
        result = {"content": [{"type": "text", "text": text}], "isError": code != 0}
    else:
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    for raw in sys.stdin:
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        reply = handle(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
