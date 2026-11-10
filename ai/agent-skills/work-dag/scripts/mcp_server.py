#!/usr/bin/env python3
"""MCP server (stdio) over dag.py, so an orchestrator can run a work DAG unattended.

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

SERVER = {"name": "work-dag", "version": "0.1.0"}
PLAN = {"type": "string", "description": "Absolute path to the plan.yaml"}
NODE = {"type": "string", "description": "Node id"}


def tool(name, description, props=None, required=None):
    props = {"plan": PLAN, **(props or {})}
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": props,
                            "required": ["plan", *(required or [])]}}


TOOLS = [
    tool("check", "Validate the graph. Hard failures must be fixed before running it."),
    tool("ready", "The dispatch list: nodes not done, whose predecessors are done and that nobody "
                  "has claimed. Says 'finished' when every sink is done."),
    tool("show", "Every node in dependency order with its state (done, claimed, ready, blocked), "
                 "and the critical path to each sink."),
    tool("brief", "A self-contained brief for one node, to hand to the agent that builds it.",
         {"id": NODE}, ["id"]),
    tool("claim", "Record that an agent is working on a ready node, so no one else takes it.",
         {"id": NODE, "agent": {"type": "string", "description": "Who is working on it"}},
         ["id", "agent"]),
    tool("deliver", "Hand in a node's deliverable: a link (file path or URL) that opens the work "
                    "itself. Refused if the link does not resolve. Ends the claim and lists what "
                    "became ready. Outcomes (sinks) then wait for the owner's acceptance.",
         {"id": NODE,
          "link": {"type": "string", "description": "Path or URL of the deliverable itself"},
          "note": {"type": "string", "description": "One line on what was produced"}},
         ["id", "link"]),
    tool("pushback", "A node cannot build on its predecessor's deliverable (missing, broken, or not "
                     "what it claims). Reopens the predecessor with the reason, and releases the "
                     "node that pushed back until the predecessor is delivered again.",
         {"id": {"type": "string", "description": "The predecessor being sent back"},
          "by": {"type": "string", "description": "The node that cannot continue"},
          "reason": {"type": "string", "description": "What is missing or wrong"}},
         ["id", "by", "reason"]),
    tool("release", "Give a claimed node back undelivered, with a note on why.",
         {"id": NODE, "note": {"type": "string"}}, ["id"]),
    tool("review", "Outcomes delivered and waiting for the owner's acceptance, with their links. "
                   "Acceptance is the owner's alone and is not available here."),
    tool("add", "Add work found along the way as a new node.",
         {"id": NODE,
          "title": {"type": "string"},
          "done_when": {"type": "string", "description": "Checkable statement of done"},
          "verify": {"type": "string", "description": "Optional extra check run in the plan "
                     "folder on top of the deliverable link; exit 0 means it passes"},
          "kind": {"type": "string", "enum": sorted(dag.KINDS)},
          "owner": {"type": "string", "description": "Required for input and decision"},
          "brief": {"type": "string", "description": "Context the builder needs"},
          "after": {"type": "array", "items": {"type": "string"},
                    "description": "Nodes that must be done first"},
          "before": {"type": "array", "items": {"type": "string"},
                     "description": "Existing nodes that must now wait for this one"}},
         ["id", "title", "done_when"]),
]


def call(name: str, args: dict) -> tuple[int, str]:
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
        return dag.do_deliver(plan, args["id"], args["link"], args.get("note"))
    if name == "pushback":
        if args.get("by") not in plan.nodes:
            return 1, f"unknown node {args.get('by')!r}"
        return dag.do_pushback(plan, args["id"], args["by"], args["reason"])
    if name == "release":
        return dag.do_release(plan, args["id"], args.get("note"))
    if name == "review":
        return dag.do_review(plan)
    return 1, f"unknown tool {name!r}"


def handle(msg: dict) -> dict | None:
    method = msg.get("method")
    mid = msg.get("id")
    if mid is None:
        return None  # notification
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
        except Exception as exc:  # report, don't crash the server
            code, text = 1, f"{type(exc).__name__}: {exc}"
        result = {"content": [{"type": "text", "text": text}], "isError": code != 0}
    else:
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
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
