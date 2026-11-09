#!/usr/bin/env python3
"""Work DAG: plan.yaml holds the work and its order; nothing about state is stored there.

Done is computed every time by running each node's `verify` command (exit 0 = its done
condition holds). Ready means not done and every predecessor done; blocked is the rest.
A sink is a node nothing depends on. While an agent works on a node, the harness records
a claim in runs.jsonl next to the plan; claims are run facts, never graph facts.

Usage: dag.py <plan.yaml> <verb> [id] [options]

  check                 validate the graph (exit 1 on a hard failure)
  ready                 nodes that are not done, whose predecessors are done, and that nobody has claimed
  show                  every node in dependency order with its state, and the critical path to each sink
  brief <id>            a self-contained brief for whoever builds the node
  claim <id> --agent A  record that agent A is working on a ready node
  release <id>          end the claim (whether or not verify now passes)
  add <id> --title T --done-when D [--verify CMD] [--kind K] [--owner O] [--brief B]
           [--after X Y] [--before Z]
                        add work found along the way
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import yaml

KINDS = {"task", "input", "decision", "question"}
REQUIRED = ("title", "kind", "done_when")
VERIFY_TIMEOUT = 120


class Plan:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.root = self.path.parent
        data = yaml.safe_load(self.path.read_text()) or {}
        self.data = data
        self.title = data.get("title", "")
        self.nodes: dict[str, dict] = data.get("nodes") or {}
        for node in self.nodes.values():
            node.setdefault("after", [])
        self._done: dict[str, bool] = {}

    # --- derived facts -------------------------------------------------

    def verify_cmd(self, key: str) -> str:
        return self.nodes[key].get("verify") or f"test -s evidence/{key}.md"

    def done(self, key: str) -> bool:
        if key not in self._done:
            try:
                # A verify may itself call dag.py; DAG_VERIFYING stops it from running
                # verifies again, so a plan can never recurse into its own checks.
                proc = subprocess.run(
                    self.verify_cmd(key), shell=True, cwd=self.root,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=VERIFY_TIMEOUT, env={**os.environ, "DAG_VERIFYING": "1"},
                )
                self._done[key] = proc.returncode == 0
            except subprocess.TimeoutExpired:
                self._done[key] = False
        return self._done[key]

    def successors(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {key: [] for key in self.nodes}
        for key, node in self.nodes.items():
            for pred in node["after"]:
                if pred in out:
                    out[pred].append(key)
        return out

    def claims(self) -> dict[str, dict]:
        """Live claims: the last event per node is a claim."""
        log = self.root / "runs.jsonl"
        live: dict[str, dict] = {}
        if not log.exists():
            return live
        for raw in log.read_text().splitlines():
            if not raw.strip():
                continue
            event = json.loads(raw)
            if event.get("event") == "claim":
                live[event["node"]] = event
            elif event.get("event") == "release":
                live.pop(event["node"], None)
        return live

    def ready(self, key: str) -> bool:
        return not self.done(key) and all(self.done(p) for p in self.nodes[key]["after"])

    def state(self, key: str, claims: dict) -> str:
        if self.done(key):
            return "done"
        if key in claims:
            return "claimed"
        return "ready" if self.ready(key) else "blocked"

    def topo(self) -> list[str]:
        order: list[str] = []
        seen: set[str] = set()

        def visit(key: str) -> None:
            if key in seen:
                return
            seen.add(key)
            for pred in self.nodes[key]["after"]:
                if pred in self.nodes:
                    visit(pred)
            order.append(key)

        for key in self.nodes:
            visit(key)
        return order

    def critical_path(self, sink: str) -> list[str]:
        memo: dict[str, list[str]] = {}

        def longest(key: str) -> list[str]:
            if key not in memo:
                if self.done(key):
                    memo[key] = []
                else:
                    best: list[str] = []
                    for pred in self.nodes[key]["after"]:
                        chain = longest(pred)
                        if len(chain) > len(best):
                            best = chain
                    memo[key] = best + [key]
            return memo[key]

        return longest(sink)

    # --- validation ----------------------------------------------------

    def find_cycle(self) -> list[str] | None:
        state: dict[str, int] = {}
        stack: list[str] = []

        def visit(key: str) -> list[str] | None:
            state[key] = 1
            stack.append(key)
            for pred in self.nodes[key]["after"]:
                if pred not in self.nodes:
                    continue
                if state.get(pred, 0) == 0:
                    found = visit(pred)
                    if found:
                        return found
                elif state[pred] == 1:
                    return stack[stack.index(pred):] + [pred]
            stack.pop()
            state[key] = 2
            return None

        for key in self.nodes:
            if state.get(key, 0) == 0:
                found = visit(key)
                if found:
                    return list(reversed(found))
        return None

    def structural(self) -> list[str]:
        hard: list[str] = []
        for key, node in self.nodes.items():
            for field in REQUIRED:
                if not node.get(field):
                    hard.append(f"{key}: missing {field}")
            if node.get("kind") and node["kind"] not in KINDS:
                hard.append(f"{key}: kind {node['kind']!r} is not one of {sorted(KINDS)}")
            if node.get("kind") in {"input", "decision"} and not node.get("owner"):
                hard.append(f"{key}: an {node['kind']} needs an owner")
            for stray in ("status", "result", "done_at", "doing_at"):
                if stray in node:
                    hard.append(f"{key}: {stray!r} is state; plan.yaml holds only work and order")
            for pred in node["after"]:
                if pred not in self.nodes:
                    hard.append(f"{key}: comes after unknown node {pred!r}")
        if not hard:
            cycle = self.find_cycle()
            if cycle:
                hard.append("cycle: " + " -> ".join(cycle))
        return hard

    def check(self) -> tuple[list[str], list[str]]:
        hard = self.structural()
        soft: list[str] = []
        if hard or os.environ.get("DAG_VERIFYING"):
            return hard, soft
        succ = self.successors()
        for key, node in self.nodes.items():
            if not node["after"] and not succ[key]:
                soft.append(f"{key} is isolated: nothing before it and nothing after it")
            if self.done(key):
                undone = [p for p in node["after"] if not self.done(p)]
                if undone:
                    soft.append(f"{key} verifies as done before {', '.join(undone)}: "
                                "its done condition is too weak, or the edge is wrong")
        return hard, soft


# --- locked writes -----------------------------------------------------

@contextmanager
def locked(root: Path):
    with open(root / ".dag.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def append_run(root: Path, event: dict) -> None:
    event["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(root / "runs.jsonl", "a") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def save_plan(plan: Plan) -> None:
    text = yaml.safe_dump(plan.data, sort_keys=False, allow_unicode=True, width=100)
    fd, tmp = tempfile.mkstemp(dir=plan.root, prefix=".plan-", suffix=".yaml")
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, plan.path)


# --- verbs (each returns (exit code, text)) -----------------------------

def describe(plan: Plan, key: str) -> str:
    node = plan.nodes[key]
    owner = f" [{node['owner']}]" if node.get("owner") else ""
    return f"{key} ({node['kind']}){owner}: {node['title']}"


def do_check(plan: Plan) -> tuple[int, str]:
    hard, soft = plan.check()
    lines = [f"HARD {h}" for h in hard] + [f"WARN {s}" for s in soft]
    if hard:
        return 1, "\n".join(lines)
    sinks = [k for k, v in plan.successors().items() if not v]
    edges = sum(len(n["after"]) for n in plan.nodes.values())
    lines.append(f"ok: {len(plan.nodes)} nodes, {edges} edges; sinks: {', '.join(sinks)}")
    return 0, "\n".join(lines)


def do_ready(plan: Plan) -> tuple[int, str]:
    claims = plan.claims()
    ready = [k for k in plan.topo() if plan.ready(k) and k not in claims]
    if not ready:
        sinks = [k for k, v in plan.successors().items() if not v]
        if all(plan.done(s) for s in sinks):
            return 0, "finished: every sink is done"
        return 0, "nothing ready" + (f"; claimed: {', '.join(claims)}" if claims else "")
    return 0, "\n".join(describe(plan, k) for k in ready)


def do_show(plan: Plan) -> tuple[int, str]:
    claims = plan.claims()
    lines = []
    for key in plan.topo():
        node = plan.nodes[key]
        after = f"  after: {', '.join(node['after'])}" if node["after"] else ""
        lines.append(f"[{plan.state(key, claims):7}] {describe(plan, key)}{after}")
    lines.append("")
    for key, succ in plan.successors().items():
        if not succ:
            path = plan.critical_path(key)
            lines.append(f"critical path to {key}: {' -> '.join(path) if path else 'done'}")
    return 0, "\n".join(lines)


def do_brief(plan: Plan, key: str) -> tuple[int, str]:
    node = plan.nodes[key]
    succ = plan.successors()[key]
    verify = plan.verify_cmd(key)
    out = [f"# {node['title']}", ""]
    if plan.title:
        out += [f"Part of: {plan.title} (plan: {plan.path})", ""]
    out += ["## Done when", node["done_when"].strip(), "",
            "## How it is checked",
            f"From `{plan.root}`, this must exit 0: `{verify}`"]
    if not node.get("verify"):
        out.append(f"Write the evidence to `{plan.root}/evidence/{key}.md`: what was produced, "
                   "where it lives, and how you confirmed the done condition holds.")
    out.append("")
    if node.get("brief"):
        out += ["## Context", node["brief"].strip(), ""]
    if node["after"]:
        out.append("## Builds on")
        for pred in node["after"]:
            evidence = plan.root / "evidence" / f"{pred}.md"
            note = f" Evidence: {evidence}" if evidence.exists() else ""
            out.append(f"- {describe(plan, pred)}.{note}")
        out.append("")
    if succ:
        out += ["## Unblocks"] + [f"- {describe(plan, s)}" for s in succ] + [""]
    if not plan.ready(key):
        out += ["## Not ready", "This node is done or a predecessor is not. Do not start it.", ""]
    out += [
        "## Scope",
        "Do only what the done condition needs. Other work you find is not yours: add it with "
        "the work-dag `add` tool (or `dag.py add`) and keep going.",
        "",
        "## Report back",
        "Produce the work and make the check above pass. The check decides whether the node is "
        "done, not your message. If you can't, say what stopped you.",
    ]
    return 0, "\n".join(out)


def do_claim(plan: Plan, key: str, agent: str) -> tuple[int, str]:
    with locked(plan.root):
        claims = plan.claims()
        if key in claims:
            return 1, f"{key} is already claimed by {claims[key].get('agent')}"
        if not plan.ready(key):
            return 1, f"{key} is not ready"
        append_run(plan.root, {"event": "claim", "node": key, "agent": agent})
    return 0, f"claimed {describe(plan, key)} for {agent}"


def do_release(plan: Plan, key: str, note: str | None) -> tuple[int, str]:
    with locked(plan.root):
        append_run(plan.root, {"event": "release", "node": key, "note": note or ""})
    plan._done.clear()
    state = "done" if plan.done(key) else "not done"
    newly = [s for s in plan.successors()[key] if plan.ready(s)]
    lines = [f"released {key}: verify says {state}"]
    lines += [f"now ready: {describe(plan, s)}" for s in newly]
    return 0, "\n".join(lines)


def do_add(path: Path, key: str, fields: dict) -> tuple[int, str]:
    root = path.resolve().parent
    with locked(root):
        plan = Plan(path)
        if key in plan.nodes:
            return 1, f"node {key!r} already exists"
        node = {"title": fields.get("title"), "kind": fields.get("kind") or "task",
                "done_when": fields.get("done_when"), "after": list(fields.get("after") or [])}
        for optional in ("verify", "owner", "brief"):
            if fields.get(optional):
                node[optional] = fields[optional]
        plan.data.setdefault("nodes", {})[key] = node
        plan.nodes = plan.data["nodes"]
        for later in fields.get("before") or []:
            if later in plan.nodes:
                plan.nodes[later].setdefault("after", []).append(key)
        hard = plan.structural()
        if hard:
            return 1, "\n".join(f"HARD {h}" for h in hard)
        save_plan(plan)
    return 0, f"added {describe(plan, key)}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path)
    parser.add_argument("verb", choices=["check", "ready", "show", "brief", "claim", "release", "add"])
    parser.add_argument("id", nargs="?")
    parser.add_argument("--agent", default="unknown")
    parser.add_argument("--note")
    parser.add_argument("--title")
    parser.add_argument("--kind")
    parser.add_argument("--done-when")
    parser.add_argument("--verify")
    parser.add_argument("--owner")
    parser.add_argument("--brief")
    parser.add_argument("--after", nargs="*", default=[])
    parser.add_argument("--before", nargs="*", default=[])
    args = parser.parse_args()

    if args.verb in {"brief", "claim", "release", "add"} and not args.id:
        parser.error(f"{args.verb} needs a node id")
    if args.verb == "add":
        code, text = do_add(args.plan, args.id, {
            "title": args.title, "kind": args.kind, "done_when": args.done_when,
            "verify": args.verify, "owner": args.owner, "brief": args.brief,
            "after": args.after, "before": args.before})
    else:
        plan = Plan(args.plan)
        if args.verb != "check":
            hard = plan.structural()
            if hard:
                print("the graph has hard failures; run check", file=sys.stderr)
                return 1
            if args.id and args.id not in plan.nodes:
                print(f"unknown node {args.id!r}", file=sys.stderr)
                return 2
        code, text = {
            "check": lambda: do_check(plan),
            "ready": lambda: do_ready(plan),
            "show": lambda: do_show(plan),
            "brief": lambda: do_brief(plan, args.id),
            "claim": lambda: do_claim(plan, args.id, args.agent),
            "release": lambda: do_release(plan, args.id, args.note),
        }[args.verb]()
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
