#!/usr/bin/env python3
"""Live dashboard for a work DAG v2, plus a desktop notification when something is your turn.

Usage: dashboard.py <plan.yaml> [--port 8765] [--host 127.0.0.1] [--interval 5]
"""

from __future__ import annotations

import argparse
import importlib
import json
import shlex
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dag  # noqa: E402

PAGE_PATH = Path(__file__).resolve().parent / "dashboard.html"

_VERIFY_CACHE: dict[tuple[str, str, str, str], bool] = {}


def owner_steps(
    cli: str, key: str, state: str, who: str, delivery: dict | None, claim: dict | None
) -> list[dict]:
    """The commands a person runs for a node that is their turn, exactly as dag.py accepts them.

    They are built here, not in the page, so the suite can run them against the engine.
    """
    deliver = f"{cli} deliver {key} --link <path or URL> --token <token printed by claim>"
    if state == "review":
        shown = dag.attempt_of(delivery or {})
        return [
            {"label": "Accept", "cmd": f"{cli} accept {key} --attempt {shown}"},
            {
                "label": "Send back",
                "cmd": f'{cli} send-back {key} --attempt {shown} --reason "<what is wrong>"',
            },
        ]
    if state == "claimed":
        return [
            {"label": "When done", "cmd": deliver},
            {
                "label": "If the token is lost, release and claim again",
                "cmd": f"{cli} release {key} --attempt {dag.attempt_of(claim or {})}",
            },
        ]
    return [
        {
            "label": "First claim it (prints a one-time token)",
            "cmd": f"{cli} claim {key} --agent {shlex.quote(who)}",
        },
        {"label": "When done", "cmd": deliver},
    ]


def snapshot(path: Path) -> dict:
    importlib.reload(dag)
    dag.clear_plan_cache()
    plan = dag.Plan(path)
    hard = plan.structural()
    if hard:
        return {"title": plan.title, "errors": hard, "nodes": []}
    for key, node in plan.nodes.items():
        if node.get("kind") == "subplan":
            continue
        delivery = plan.latest_delivery(key)
        if delivery:
            cache_key = (
                key,
                str(delivery.get("at", "")),
                str(delivery.get("link", "")),
                str(node.get("verify", "")),
            )
            if cache_key in _VERIFY_CACHE:
                plan._delivered[key] = _VERIFY_CACHE[cache_key]
            else:
                _VERIFY_CACHE[cache_key] = plan.delivered(key)
    _, soft = plan.check()
    succ = plan.successors()
    claims = plan.claims()
    depth: dict[str, int] = {}
    for key in plan.topo():
        preds = [p for p in plan.local_preds(key) if p in depth]
        depth[key] = 1 + max((depth[p] for p in preds), default=-1)
    cli = f"python3 {shlex.quote(str(Path(dag.__file__).resolve()))} {shlex.quote(str(plan.path))}"
    nodes = []
    for key in plan.topo():
        node = plan.nodes[key]
        delivery = plan.latest_delivery(key)
        state = plan.state(key)
        sink = not succ[key]
        person = node.get("kind") in {"input", "decision"} and node.get("owner")
        # A person-owned node stays the person's turn while they hold its claim: delivery
        # needs that claim's token.
        your_turn = (state in {"ready", "claimed"} and bool(person)) or (
            sink and node.get("kind") != "subplan" and state == "review"
        )
        steps = (
            owner_steps(cli, key, state, str(person or plan.owner), delivery, claims.get(key))
            if your_turn
            else []
        )
        # A gate that has used its review rounds with findings still open is the owner's turn:
        # nobody else may close a finding or allow more rounds.
        is_gate = node.get("kind") == "gate"
        used_rounds, allowed_rounds = plan.review_rounds(key) if is_gate else (0, 0)
        at_limit = is_gate and plan.at_review_limit(key)
        if at_limit:
            your_turn = True
            steps = [
                {
                    "label": "Close a finding you accept or judge wrong",
                    "cmd": f'{cli} resolve-finding {key} --finding <ref> --resolution '
                    f'repaired|invalid|requirement-change --link <evidence> --reason "<why>"',
                },
                {
                    "label": "Or allow more review rounds",
                    "cmd": f'{cli} allow-reviews {key} --rounds 1 --note "<your words>"',
                },
            ]
        last_review = next(
            (e for e in reversed(plan.history(key)) if e.get("event") == "review" and e.get("outcome") in {"pass", "findings"}),
            None,
        ) if is_gate else None
        receipt = plan.node_receipt(key)
        nodes.append(
            {
                "id": key,
                "title": node["title"],
                "kind": node["kind"],
                "owner": node.get("owner"),
                "done_when": node["done_when"],
                "brief": node.get("brief"),
                "verify": node.get("verify"),
                "files": node.get("files") or [],
                "implements": node.get("implements") or [],
                "contracts": node.get("contracts") or [],
                "subplan": node.get("subplan"),
                "after": plan.local_preds(key),
                "remote_after": [r[0] for r in plan.remote_preds(key)],
                "sink": sink,
                "depth": depth[key],
                "state": state,
                "your_turn": your_turn,
                "steps": steps,
                "agent": claims.get(key, {}).get("agent") or receipt.get("agent"),
                "link": delivery["link"] if (delivery and plan.delivered(key)) else None,
                "handoff": (
                    str(plan.root / delivery["handoff"])
                    if (delivery and delivery.get("handoff") and plan.delivered(key))
                    else None
                ),
                "attempt": dag.attempt_of(claims[key]) if key in claims else None,
                "review_rounds": used_rounds,
                "review_cap": allowed_rounds,
                "at_review_limit": at_limit,
                "notes": [
                    {"severity": n.get("severity"), "node": n.get("node"), "summary": n.get("summary")}
                    for n in (last_review or {}).get("notes") or []
                ],
                "waits_on": [p for p in plan.local_preds(key) if not plan.done(p)]
                + [r[0] for r in plan.remote_preds(key) if not plan.remote_done(r[1], r[2])],
                "findings": (
                    [
                        {"ref": f["ref"], "node": f.get("node"), "summary": f["summary"]}
                        for f in plan.findings(key)[0]
                    ]
                    if node.get("kind") == "gate"
                    else []
                ),
                "receipt": receipt,
                "pushbacks": [
                    {"by": p["by"], "reason": p["reason"]}
                    for p in plan.pushbacks_since_delivery(key)
                ],
            }
        )
    paths = {k: plan.critical_path(k) for k in plan.nodes if not succ[k]}
    reqs = plan.spec_requirements()
    gaps = plan.pair_gaps()
    covered = {item for n in plan.nodes.values() for item in (n.get("implements") or [])}
    coverage = {
        "req_total": len(reqs),
        "req_covered": sum(1 for r in reqs if r in covered),
        "gap_total": len(gaps),
        "gap_covered": sum(1 for g in gaps if g in covered),
    }
    recent = [e for e in plan.events][-15:]
    sealed = plan.seal()
    return {
        "title": plan.title,
        "owner": plan.owner,
        "seal": (
            {
                "at": sealed.get("at"),
                "by": sealed.get("by"),
                "note": sealed.get("note"),
                "outcomes": sorted((sealed.get("promises") or {}).get("outcomes") or {}),
                "requirements": len((sealed.get("promises") or {}).get("requirements") or []),
            }
            if sealed
            else None
        ),
        "seal_required": plan.seal_required(),
        "seal_problems": plan.seal_problems(),
        "errors": [],
        "warnings": soft,
        "nodes": nodes,
        "cli": cli,
        "coverage": coverage,
        "critical": paths,
        "recent": list(reversed(recent)),
        "updated": time.strftime("%H:%M:%S"),
    }


class State:
    def __init__(self, path: Path, interval: float):
        self.path = path
        self.interval = interval
        self.data: dict = {"nodes": [], "errors": [], "title": "loading"}
        self.notified: set[str] = set()
        self.lock = threading.Lock()

    def refresh_forever(self) -> None:
        first = True
        while True:
            try:
                data = snapshot(self.path)
                dag.write_static_dashboard(self.path, data)
            except Exception as exc:
                data = {**self.data, "errors": [f"{type(exc).__name__}: {exc}"]}
            with self.lock:
                self.data = data
            turn = {n["id"] for n in data.get("nodes", []) if n["your_turn"]}
            new = turn - self.notified
            if new and not first:
                self.notify(data, new)
            self.notified = turn
            first = False
            time.sleep(self.interval)

    def notify(self, data: dict, new: set[str]) -> None:
        if not shutil.which("notify-send"):
            return
        by_id = {n["id"]: n for n in data["nodes"]}
        for key in sorted(new):
            node = by_id[key]
            verb = "Accept" if node["state"] == "review" else "Your turn"
            subprocess.run(
                [
                    "notify-send",
                    "-a",
                    "work-dag",
                    f"{verb}: {node['title']}",
                    node["link"] or node["done_when"],
                ],
                check=False,
            )


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/state"):
                with state.lock:
                    body = json.dumps(state.data, ensure_ascii=False).encode()
                kind = "application/json"
            elif self.path in {"/", "/index.html"}:
                body = PAGE_PATH.read_text(encoding="utf-8").encode()
                kind = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002
            pass

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("plan", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=2)
    args = parser.parse_args()
    state = State(args.plan.resolve(), args.interval)
    threading.Thread(target=state.refresh_forever, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    print(f"work-dag dashboard: http://{args.host}:{args.port}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
