#!/usr/bin/env python3
"""Work DAG: plan.yaml holds the work and its order; nothing about state is stored there.

What happens to the work is an append-only event log, runs.jsonl, next to the plan:
claims, deliveries (with a link to the deliverable), pushbacks from the node that builds on
it, and acceptances by the owner. Every state is computed from the plan plus that log:

  delivered  the latest delivery's link resolves (a file that exists or a URL that answers),
             no pushback came after it, and the node's own `verify` (if any) exits 0
  done       delivered; for a sink, also accepted by the plan's owner after that delivery
  ready      not done, not claimed, every predecessor done
  blocked    the rest

Usage: dag.py <plan.yaml> <verb> [id] [options]

  check                          validate the graph (exit 1 on a hard failure)
  ready                          the dispatch list
  show                           every node with its state, and the critical path to each sink
  brief <id>                     a self-contained brief for whoever builds the node
  claim <id> --agent A           an agent takes a ready node
  deliver <id> --link L [--note N]
                                 hand in the deliverable; ends the claim
  pushback <id> --by B --reason R
                                 node B can't build on <id>'s deliverable; reopens <id>
  release <id> [--note N]        give a node back undelivered; ends the claim
  review                         delivered sinks waiting for the owner's acceptance, with links
  accept <id>                    the owner accepts a delivered sink (people only; not on MCP)
  add <id> --title T --done-when D [--verify CMD] [--kind K] [--owner O] [--brief B]
           [--after X ...] [--before Z ...]
                                 add work found along the way
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import yaml

KINDS = {"task", "input", "decision", "question"}
REQUIRED = ("title", "kind", "done_when")
VERIFY_TIMEOUT = 120
URL_TIMEOUT = 15


def link_resolves(link: str, root: Path) -> bool:
    if link.startswith(("http://", "https://")):
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(link, method=method,
                                             headers={"User-Agent": "work-dag"})
                with urllib.request.urlopen(req, timeout=URL_TIMEOUT) as resp:
                    if resp.status < 400:
                        return True
            except Exception:
                continue
        return False
    path = Path(os.path.expanduser(link))
    if not path.is_absolute():
        path = root / path
    return path.is_dir() or (path.is_file() and path.stat().st_size > 0)


class Plan:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.root = self.path.parent
        self.data = yaml.safe_load(self.path.read_text()) or {}
        self.title = self.data.get("title", "")
        self.owner = self.data.get("owner", "carlos")
        self.nodes: dict[str, dict] = self.data.get("nodes") or {}
        for node in self.nodes.values():
            node.setdefault("after", [])
            node.setdefault("files", [])
            node.setdefault("implements", [])
        self.events = self._read_events()
        self._delivered: dict[str, bool] = {}

    def ancestors(self, key: str) -> set[str]:
        out: set[str] = set()
        stack = list(self.nodes.get(key, {}).get("after", []))
        while stack:
            cur = stack.pop()
            if cur not in out and cur in self.nodes:
                out.add(cur)
                stack.extend(self.nodes[cur].get("after", []))
        return out

    def spec_requirements(self) -> list[str]:
        spec = self.root / "spec.md"
        if not spec.is_file():
            return []
        found = re.findall(r"\bREQ-[A-Z0-9-]+\b", spec.read_text())
        return list(dict.fromkeys(found))

    def pair_gaps(self) -> list[str]:
        pairs = self.root / "pairs.csv"
        if not pairs.is_file():
            return []
        found = re.findall(r"\bGAP-[A-Z0-9-]+\b", pairs.read_text())
        return list(dict.fromkeys(found))

    # --- the log ---------------------------------------------------------

    def _read_events(self) -> list[dict]:
        log = self.root / "runs.jsonl"
        if not log.exists():
            return []
        return [json.loads(raw) for raw in log.read_text().splitlines() if raw.strip()]

    def history(self, key: str) -> list[dict]:
        return [e for e in self.events if e.get("node") == key]

    def latest_delivery(self, key: str) -> dict | None:
        """The current delivery: the last one, unless a pushback came after it."""
        current = None
        for event in self.history(key):
            if event["event"] == "deliver":
                current = event
            elif event["event"] == "pushback":
                current = None
        return current

    def pushbacks_since_delivery(self, key: str) -> list[dict]:
        out: list[dict] = []
        for event in self.history(key):
            if event["event"] == "deliver":
                out = []
            elif event["event"] == "pushback":
                out.append(event)
        return out

    def claims(self) -> dict[str, dict]:
        live: dict[str, dict] = {}
        for event in self.events:
            if event["event"] == "claim":
                live[event["node"]] = event
            elif event["event"] in {"deliver", "release"}:
                live.pop(event["node"], None)
        return live

    def accepted(self, key: str) -> bool:
        delivery = self.latest_delivery(key)
        if not delivery:
            return False
        after = False
        for event in self.history(key):
            if event is delivery:
                after = True
            elif after and event["event"] == "accept":
                return True
        return False

    # --- derived facts ---------------------------------------------------

    def is_sink(self, key: str) -> bool:
        return not self.successors()[key]

    def delivered(self, key: str) -> bool:
        if key not in self._delivered:
            delivery = self.latest_delivery(key)
            ok = bool(delivery) and link_resolves(delivery["link"], self.root)
            if ok and self.nodes[key].get("verify") and not os.environ.get("DAG_VERIFYING"):
                try:
                    proc = subprocess.run(
                        self.nodes[key]["verify"], shell=True, cwd=self.root,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=VERIFY_TIMEOUT, env={**os.environ, "DAG_VERIFYING": "1"},
                    )
                    ok = proc.returncode == 0
                except subprocess.TimeoutExpired:
                    ok = False
            self._delivered[key] = ok
        return self._delivered[key]

    def done(self, key: str) -> bool:
        if not self.delivered(key):
            return False
        node = self.nodes[key]
        if node.get("kind") in {"input", "decision"} and node.get("owner") == self.owner:
            return True
        return self.accepted(key) if self.is_sink(key) else True

    def ready(self, key: str) -> bool:
        return (not self.done(key) and key not in self.claims()
                and not (self.is_sink(key) and self.delivered(key))
                and all(self.done(p) for p in self.nodes[key]["after"]))

    def state(self, key: str) -> str:
        if self.done(key):
            return "done"
        if self.delivered(key):
            return "review"
        if key in self.claims():
            return "claimed"
        return "ready" if self.ready(key) else "blocked"

    def successors(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {key: [] for key in self.nodes}
        for key, node in self.nodes.items():
            for pred in node["after"]:
                if pred in out:
                    out[pred].append(key)
        return out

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

    # --- validation ------------------------------------------------------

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
            for stray in ("status", "result", "link", "done_at", "doing_at"):
                if stray in node:
                    hard.append(f"{key}: {stray!r} is state; it belongs in runs.jsonl, not the plan")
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
        reqs = self.spec_requirements()
        gaps = self.pair_gaps()
        covered: set[str] = set()
        for node in self.nodes.values():
            covered.update(node.get("implements") or [])
        for req in reqs:
            if req not in covered:
                hard.append(f"spec.md requirement {req} is not covered by any node's implements list")
        for gap in gaps:
            if gap not in covered:
                hard.append(f"pairs.csv gap {gap} is not covered by any node's implements list")
        anc = {k: self.ancestors(k) for k in self.nodes}
        keys = list(self.nodes.keys())
        for i, u in enumerate(keys):
            nu = self.nodes[u]
            if nu.get("kind") != "task" or self.done(u):
                continue
            u_files = set(nu.get("files") or [])
            if not u_files:
                continue
            for v in keys[i + 1:]:
                nv = self.nodes[v]
                if nv.get("kind") != "task" or self.done(v):
                    continue
                if u in anc[v] or v in anc[u]:
                    continue
                shared = sorted(u_files & set(nv.get("files") or []))
                if shared:
                    hard.append(
                        f"parallel write conflict on {shared[0]} between {u} and {v}; "
                        "add an ordering edge or split into separate files"
                    )
        for key, node in self.nodes.items():
            if not node["after"] and not succ[key]:
                soft.append(f"{key} is isolated: nothing before it and nothing after it")
            if node.get("kind") == "task":
                combined = f"{node.get('done_when', '')}\n{node.get('brief', '')}"
                if not node.get("brief") and re.search(
                    r"\b(Portal task [0-9a-f]{8}|[A-Z]{2,10}-\d+)\b",
                    node.get("done_when", ""),
                ):
                    soft.append(f"{key}: done_when points to an external ticket without a self-contained brief")
                if re.search(r"\b(see spec\.md|per R2ouk)\b", combined, re.IGNORECASE):
                    hard.append(f"{key}: contains external pointer shorthand instead of a self-contained brief")
                if reqs and not self.is_sink(key) and not self.done(key):
                    if not (node.get("files") or []):
                        soft.append(f"{key}: task node in spec-driven plan has no declared files list")
                    if not (node.get("implements") or []):
                        soft.append(f"{key}: task node in spec-driven plan has no declared implements list")
            delivery = self.latest_delivery(key)
            if delivery and not self.delivered(key):
                soft.append(f"{key}: its deliverable {delivery['link']} does not resolve "
                            "or its verify fails")
        return hard, soft


# --- writes ----------------------------------------------------------------

@contextmanager
def locked(root: Path):
    with open(root / ".dag.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def log_event(root: Path, event: dict) -> None:
    event["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(root / "runs.jsonl", "a") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    write_static_dashboard(root / "plan.yaml")


def save_plan(plan: Plan) -> None:
    text = yaml.safe_dump(plan.data, sort_keys=False, allow_unicode=True, width=100)
    fd, tmp = tempfile.mkstemp(dir=plan.root, prefix=".plan-", suffix=".yaml")
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    os.replace(tmp, plan.path)
    write_static_dashboard(plan.path)


def write_static_dashboard(path: Path, state: dict | None = None) -> None:
    if os.environ.get("DAG_VERIFYING") or os.environ.get("DAG_SNAPSHOT"):
        return
    try:
        if not path.is_file():
            return
        if state is None:
            os.environ["DAG_SNAPSHOT"] = "1"
            try:
                import dashboard
                state = dashboard.snapshot(path)
            finally:
                os.environ.pop("DAG_SNAPSHOT", None)
        tpl = (Path(__file__).resolve().parent / "dashboard.html").read_text()
        payload = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
        html = tpl.replace("<script>", f"<script>window.__INITIAL_STATE__ = {payload};\n", 1)
        for name in ("index.html", "progress.html"):
            (path.parent / name).write_text(html)
    except Exception:
        pass


# --- verbs: each returns (exit code, text) -----------------------------------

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
    reqs = plan.spec_requirements()
    gaps = plan.pair_gaps()
    cov = ""
    if reqs or gaps:
        covered = { item for n in plan.nodes.values() for item in (n.get("implements") or []) }
        r_ok = sum(1 for r in reqs if r in covered)
        g_ok = sum(1 for g in gaps if g in covered)
        cov = f"; coverage: REQ {r_ok}/{len(reqs)}, GAP {g_ok}/{len(gaps)}"
    lines.append(f"ok: {len(plan.nodes)} nodes, {edges} edges; sinks: {', '.join(sinks)}{cov}")
    return 0, "\n".join(lines)


def do_ready(plan: Plan) -> tuple[int, str]:
    write_static_dashboard(plan.path)
    ready = [k for k in plan.topo() if plan.ready(k)]
    if ready:
        return 0, "\n".join(describe(plan, k) for k in ready)
    sinks = [k for k in plan.nodes if plan.is_sink(k)]
    if all(plan.done(s) for s in sinks):
        return 0, "finished: every sink is accepted"
    waiting = [s for s in sinks if plan.delivered(s) and not plan.done(s)]
    claims = list(plan.claims())
    parts = ["nothing ready"]
    if claims:
        parts.append(f"claimed: {', '.join(claims)}")
    if waiting:
        parts.append(f"waiting for {plan.owner}'s acceptance: {', '.join(waiting)}")
    return 0, "; ".join(parts)


def do_show(plan: Plan) -> tuple[int, str]:
    lines = []
    for key in plan.topo():
        node = plan.nodes[key]
        after = f"  after: {', '.join(node['after'])}" if node["after"] else ""
        delivery = plan.latest_delivery(key)
        link = f"  -> {delivery['link']}" if delivery and plan.delivered(key) else ""
        lines.append(f"[{plan.state(key):7}] {describe(plan, key)}{after}{link}")
    lines.append("")
    for key in plan.nodes:
        if plan.is_sink(key):
            path = plan.critical_path(key)
            lines.append(f"critical path to {key}: {' -> '.join(path) if path else 'done'}")
    return 0, "\n".join(lines)


def do_brief(plan: Plan, key: str) -> tuple[int, str]:
    node = plan.nodes[key]
    succ = plan.successors()[key]
    out = [f"# {node['title']}", ""]
    if plan.title:
        out += [f"Part of: {plan.title} (plan: {plan.path})", ""]
    if node.get("implements"):
        out += ["## Implements", ", ".join(node["implements"]), ""]
    if node.get("files"):
        out += ["## Target files (exclusive write scope)", *[f"- `{f}`" for f in node["files"]], ""]
    out += ["## Done when", node["done_when"].strip(), ""]
    if node.get("brief"):
        out += ["## Context", node["brief"].strip(), ""]
    pushbacks = plan.pushbacks_since_delivery(key)
    if pushbacks:
        out.append("## Sent back")
        out += [f"- by {p['by']}: {p['reason']}" for p in pushbacks]
        out.append("")
    if node["after"]:
        out.append("## Builds on (open each one before you start)")
        for pred in node["after"]:
            delivery = plan.latest_delivery(pred)
            link = delivery["link"] if delivery else "no deliverable"
            out.append(f"- {describe(plan, pred)}: {link}")
        out += ["",
                "If any of these is missing, broken or not what its title says, you cannot "
                "continue: push it back with `pushback <id> --by "
                f"{key} --reason \"...\"` and stop. That reopens it."]
        out.append("")
    if succ:
        out += ["## Unblocks"] + [f"- {describe(plan, s)}" for s in succ] + [""]
    claims = plan.claims()
    if key in claims:
        out += ["## Claimed", f"Claimed by `{claims[key].get('agent', 'unknown')}`.", ""]
    elif not plan.ready(key):
        out += ["## Not ready", "This node is not ready (done or waiting on a "
                "predecessor). Do not start it.", ""]
    out += [
        "## Scope",
        "Do only what the done condition needs. Other work you find is not yours: report it to "
        "the coordinator to add with `add` and keep going. Do not run test suites, typechecks, "
        "or E2E verifications inside a builder subagent loop; verification is externalized and "
        "run by the coordinator at delivery or in batches.",
        "",
        "## Deliver",
        f"Hand in a link to the deliverable itself: `deliver {key} --link <path or URL>`. The "
        "link must open the work (a file, a commit, a page), not a note about it. A missing or "
        "dead link is not done.",
    ]
    if node.get("verify"):
        out.append(f"Coordinator verification check (run externally on deliver, from {plan.root}): `{node['verify']}`")
    if plan.is_sink(key):
        out.append(f"This is an outcome: {plan.owner} accepts it after you deliver.")
    return 0, "\n".join(out)


def do_claim(plan: Plan, key: str, agent: str) -> tuple[int, str]:
    with locked(plan.root):
        plan = Plan(plan.path)
        if key in plan.claims():
            return 1, f"{key} is already claimed by {plan.claims()[key].get('agent')}"
        if not plan.ready(key):
            return 1, f"{key} is not ready ({plan.state(key)})"
        log_event(plan.root, {"event": "claim", "node": key, "agent": agent})
    return 0, f"claimed {describe(plan, key)} for {agent}"


def do_deliver(plan: Plan, key: str, link: str, note: str | None) -> tuple[int, str]:
    if not link_resolves(link, plan.root):
        return 1, f"{link} does not resolve; nothing was delivered"
    with locked(plan.root):
        log_event(plan.root, {"event": "deliver", "node": key, "link": link, "note": note or ""})
    plan = Plan(plan.path)
    if not plan.delivered(key):
        return 1, f"{key}: delivered {link}, but its verify fails, so it is not done"
    lines = [f"delivered {key}: {link}"]
    if plan.is_sink(key):
        lines.append(f"waiting for {plan.owner}'s acceptance")
    lines += [f"now ready: {describe(plan, s)}" for s in plan.successors()[key] if plan.ready(s)]
    return 0, "\n".join(lines)


def do_pushback(plan: Plan, key: str, by: str, reason: str) -> tuple[int, str]:
    if by not in plan.nodes or key not in plan.nodes[by]["after"]:
        return 1, f"{by} does not build on {key}; only a successor can push back"
    with locked(plan.root):
        log_event(plan.root, {"event": "pushback", "node": key, "by": by, "reason": reason})
        for later in [by]:
            if later in Plan(plan.path).claims():
                log_event(plan.root, {"event": "release", "node": later,
                                      "note": f"waiting on {key}: {reason}"})
    return 0, f"{key} reopened by {by}: {reason}"


def do_release(plan: Plan, key: str, note: str | None) -> tuple[int, str]:
    with locked(plan.root):
        log_event(plan.root, {"event": "release", "node": key, "note": note or ""})
    return 0, f"released {key} undelivered"


def do_review(plan: Plan) -> tuple[int, str]:
    waiting = [k for k in plan.topo()
               if plan.is_sink(k) and plan.delivered(k) and not plan.accepted(k)]
    if not waiting:
        return 0, "nothing waiting for acceptance"
    return 0, "\n".join(f"{describe(plan, k)}\n  {(plan.latest_delivery(k) or {}).get('link')}"
                        for k in waiting)


def do_accept(plan: Plan, key: str) -> tuple[int, str]:
    if not plan.is_sink(key):
        return 1, f"{key} is not an outcome; its successors accept it by building on it"
    if not plan.delivered(key):
        return 1, f"{key} has no deliverable that resolves; nothing to accept"
    with locked(plan.root):
        log_event(plan.root, {"event": "accept", "node": key, "by": plan.owner})
    return 0, f"accepted {key}"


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


VERBS_WITH_ID = {"brief", "claim", "deliver", "pushback", "release", "accept", "add"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plan", type=Path)
    parser.add_argument("verb", choices=["check", "ready", "show", "brief", "claim", "deliver",
                                         "pushback", "release", "review", "accept", "add"])
    parser.add_argument("id", nargs="?")
    parser.add_argument("--agent", default="unknown")
    parser.add_argument("--link")
    parser.add_argument("--note")
    parser.add_argument("--by")
    parser.add_argument("--reason")
    parser.add_argument("--title")
    parser.add_argument("--kind")
    parser.add_argument("--done-when")
    parser.add_argument("--verify")
    parser.add_argument("--owner")
    parser.add_argument("--brief")
    parser.add_argument("--after", nargs="*", default=[])
    parser.add_argument("--before", nargs="*", default=[])
    args = parser.parse_args()

    if args.verb in VERBS_WITH_ID and not args.id:
        parser.error(f"{args.verb} needs a node id")
    if args.verb == "deliver" and not args.link:
        parser.error("deliver needs --link")
    if args.verb == "pushback" and not (args.by and args.reason):
        parser.error("pushback needs --by and --reason")
    if args.verb == "add":
        code, text = do_add(args.plan, args.id, {
            "title": args.title, "kind": args.kind, "done_when": args.done_when,
            "verify": args.verify, "owner": args.owner, "brief": args.brief,
            "after": args.after, "before": args.before})
    else:
        plan = Plan(args.plan)
        if args.verb != "check":
            if plan.structural():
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
            "deliver": lambda: do_deliver(plan, args.id, args.link, args.note),
            "pushback": lambda: do_pushback(plan, args.id, args.by, args.reason),
            "release": lambda: do_release(plan, args.id, args.note),
            "review": lambda: do_review(plan),
            "accept": lambda: do_accept(plan, args.id),
        }[args.verb]()
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
