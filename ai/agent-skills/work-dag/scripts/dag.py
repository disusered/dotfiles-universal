#!/usr/bin/env python3
"""Work DAG v2: plan.yaml holds the work and its order; nothing about state is stored there.

What happens to the work is an append-only event log, runs.jsonl, next to the plan:
claims, deliveries (with link + verification/telemetry receipt fields), pushbacks (including
cascading transitive invalidation), and acceptances by the owner. Every state and receipt is
computed from the plan plus that log:

  delivered  the latest delivery's link resolves (a file that exists or a URL that answers),
             no pushback came after it, and the node's own `verify` (if any) exits 0
             (for `subplan` nodes, delivered iff every sink of the child plan is done)
  done       delivered; for a non-subplan sink, also accepted by the plan's owner after delivery
  ready      not done, not claimed, not a subplan wrapper, every local & remote predecessor done
  blocked    the rest

Usage: dag.py <plan.yaml> <verb> [id] [options]

  check                          validate the graph (exit 1 on a hard failure)
  ready                          the dispatch list
  show                           every node with its state, and the critical path to each sink
  status                         the current view in plain language, owner's actions first; also
                                 written to current.md beside the plan on every event
  brief <id>                     a self-contained brief (with 1-hop contracts slice) for builders
  claim <id> --agent A           an agent takes a ready node and gets a one-time attempt token
                                 (gates are refused: only review-gate claims and completes them)
  deliver <id> --link L --token T [--handoff H] [--session S] [--harness H] [--effort E]
          [--note N] [--agent A] [--model M] [--tokens T] [--cost C]
                                 the live claim hands in the deliverable. A task or question
                                 needs the worker's handoff file (default
                                 handoffs/<id>.<attempt>.md). --session names the worker's
                                 transcript, receipt or id, and usage is measured from it
  review-gate <id> [--model M] [--effort E] [--max-turns N] [--max-budget-usd U] [--timeout S]
                                 derive a gate's inputs, launch the read-only reviewer, keep its
                                 receipt, and complete the gate only on a valid, fresh pass
  resolve-finding <gate> --finding F --resolution repaired|invalid|requirement-change
           --link EVIDENCE --reason R
                                 the owner closes a review finding on evidence (people only)
  allow-reviews <gate> --rounds N --note WORDS
                                 the owner allows a gate more review rounds (people only; not on
                                 MCP). A gate gets three rounds of findings by default
                                 (`review_rounds:` on the gate or the plan changes that). After
                                 the last one no review is launched: the gate goes to the owner
                                 with its findings open
  pushback <id> --by B --reason R [--token T]
                                 B's live claim (or an open finding of gate B against <id>'s
                                 reviewed work) reopens ancestor <id> and cascades in-between
  release <id> --token T | --attempt A [--note N]
                                 give a node back undelivered; ends that attempt's claim
  review                         delivered sinks waiting for the owner's verdict, with their
                                 links, delivery attempts and the two commands below
  seal [--note WORDS]            the owner confirms what the plan promises (people only; not on
                                 MCP): its release documents, outcomes with their criteria, and
                                 requirements. Afterwards the task plan may change, but a plan
                                 that no longer matches its seal stops dispatching. A plan with
                                 `seal: required` cannot start until it is sealed
  accept <id> [--attempt A] [--note WORDS] [--agent WHO]
                                 the owner accepts a delivered sink (people only; not on MCP);
                                 with --attempt, only if that delivery is still the current one.
                                 --note keeps the owner's words; --agent names who ran the
                                 command when the owner delegated it
  send-back <id> --attempt A --reason R [--link EVIDENCE]
                                 the owner sends back the delivery that was shown (people only;
                                 not on MCP): reopens the sink, never a newer result
  add <id> --title T --done-when D [--verify CMD] [--kind K] [--owner O] [--brief B]
           [--subplan S] [--files F ...] [--implements I ...] [--contracts C ...]
           [--after X ...] [--before Z ...]
                                 add work found along the way
  export-artifact [--slug S] [--output P]
                                 emit declarative portal.artifact.v1 JSON via portal_export.py
  sync-portal [--slug S] [--output P] [--portal-dir D] [--validate-only] [--actor A]
                                 validate (and publish unless --validate-only) via portalctl

A claim token proves possession of the current attempt, nothing more: it is not an authenticated
identity, and a caller with a shell can still edit the log. `accept`, `send-back` and
`resolve-finding` record the owner's name without establishing who ran them. See SKILL.md for
the boundaries.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

KINDS = {"task", "input", "decision", "question", "gate", "subplan"}
REQUIRED = ("title", "kind", "done_when")
VERIFY_TIMEOUT = 120
URL_TIMEOUT = 15

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
REMOTE_REF_RE = re.compile(
    r"^plan://([a-z0-9]+(?:-[a-z0-9]+)*)#([a-z0-9]+(?:-[a-z0-9]+)*)$"
)

_PLAN_CACHE: dict[Path, "Plan"] = {}
_LOADING_STACK: list[Path] = []


def clear_plan_cache() -> None:
    _PLAN_CACHE.clear()
    _LOADING_STACK.clear()


def parse_remote_ref(ref: str) -> tuple[str, str] | None:
    match = REMOTE_REF_RE.match(ref)
    if not match:
        return None
    return match.group(1), match.group(2)


def link_resolves(link: str, root: Path) -> bool:
    if link.startswith(("http://", "https://")):
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(
                    link,
                    method=method,
                    headers={"User-Agent": "work-dag"},
                )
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


def git_head_rev(cwd: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            rev = proc.stdout.strip()
            return rev or None
    except Exception:
        pass
    return None


# --- attempts and input identity ---------------------------------------------

ENGINE_FILES = {
    "runs.jsonl",
    ".dag.lock",
    "index.html",
    "progress.html",
    "portal-artifact.json",
    ".receipts",
    "handoffs",
    "current.md",
    ".telemetry",
}
SKIPPED_DIRS = {".git", "node_modules", "__pycache__", ".venv"}
MAX_TREE_FILES = 5000

# --- handoffs ----------------------------------------------------------------
#
# A worker's result lives in a file in the plan folder, not in a chat reply: a reply is lost with
# its session, and the next agent cannot build on it. `deliver` therefore requires a handoff for
# work an agent does. Gates hand in their review receipt; the owner's own `input` and `decision`
# nodes need none.

SEAL_DOCS = ("release.md", "spec.md", "contracts.yaml", "pairs.csv")
HANDOFF_KINDS = {"task", "question"}
HANDOFF_SECTIONS = ("Result", "Evidence", "Decisions", "Open", "Next")
HANDOFF_TEMPLATE = """\
## Result
What now exists, in one or two sentences, and where it is.

## Evidence
What you ran or observed that shows it works, with the output that matters. Say what you did not check.

## Decisions
Choices you made that the plan did not dictate, each with its reason. Write "None." if there were none.

## Open
Defects, risks and doubts you are leaving behind, including any sign that the agreed requirement is wrong. Write "None." if there are none.

## Next
What the next agent or the owner should do with this.
"""


def handoff_default(root: Path, key: str, attempt: str) -> Path:
    return root / "handoffs" / f"{key}.{attempt}.md"


def handoff_problem(path: Path) -> str | None:
    """Why `path` is not a usable handoff; None when it is one."""
    if not path.is_file() or path.stat().st_size == 0:
        return f"the handoff {path} does not exist or is empty"
    sections: dict[str, str] = {}
    current: str | None = None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            name = heading.group(1).strip().lower()
            current = next((s for s in HANDOFF_SECTIONS if name.startswith(s.lower())), None)
            if current:
                sections.setdefault(current, "")
        elif current:
            sections[current] += line.strip()
    missing = [s for s in HANDOFF_SECTIONS if s not in sections]
    if missing:
        return f"the handoff {path} has no section: {', '.join(missing)}"
    empty = [s for s in HANDOFF_SECTIONS if not sections[s]]
    if empty:
        return f"the handoff {path} has nothing under: {', '.join(empty)} (write \"None.\" if so)"
    template = {
        line.strip() for line in HANDOFF_TEMPLATE.splitlines() if line.strip() and not line.startswith("#")
    }
    copied = [s for s in HANDOFF_SECTIONS if sections[s] in template]
    if copied:
        return f"the handoff {path} still holds the template text under: {', '.join(copied)}"
    return None


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_attempt() -> tuple[str, str, str]:
    """A fresh (token, attempt id, token hash). Only the id and the hash are ever logged."""
    token = secrets.token_hex(16)
    digest = token_digest(token)
    return token, digest[:12], digest


def attempt_of(claim: dict) -> str:
    """The public id of a claim's attempt; claims logged before tokens existed are `legacy`."""
    return str(claim.get("attempt") or "legacy")


def canonical_digest(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_toplevel(cwd: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return Path(proc.stdout.strip())
    except Exception:
        pass
    return None


def fingerprint(ref: str, root: Path, alt_root: Path | None = None) -> dict[str, Any]:
    """Content identity of a deliverable link or declared file, or why it has none.

    Relative paths resolve against the plan folder, then `alt_root` (the repository). An input
    without a sha256 is `unpinned`: a review cannot establish its freshness and says so.
    """
    if ref.startswith(("http://", "https://")):
        return {
            "ref": ref,
            "type": "url",
            "sha256": None,
            "unpinned": "remote content is not fingerprinted",
        }
    path = Path(os.path.expanduser(ref))
    if not path.is_absolute():
        candidates = [root / path] + ([alt_root / path] if alt_root else [])
        path = next((c for c in candidates if c.exists()), candidates[0])
    out: dict[str, Any] = {"ref": ref, "path": str(path)}
    try:
        if path.is_file():
            return {**out, "type": "file", "sha256": sha256_file(path)}
        if path.is_dir():
            plan_root = root.resolve()
            entries: list[str] = []
            unreadable: list[OSError] = []
            for cur, dirs, files in os.walk(path, onerror=unreadable.append):
                here = Path(cur)
                # The engine's own files in the plan folder change on every event; they are
                # never part of the reviewed work.
                owned = ENGINE_FILES if here.resolve() == plan_root else set()
                dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS and d not in owned]
                # A linked folder is not walked. Its target is part of the identity, so that
                # repointing it reads as a change instead of going unseen.
                entries += [
                    f"{(here / d).relative_to(path).as_posix()}\0link:{os.readlink(here / d)}"
                    for d in dirs
                    if (here / d).is_symlink()
                ]
                for name in files:
                    item = here / name
                    if name in owned or not item.is_file():
                        continue
                    entries.append(f"{item.relative_to(path).as_posix()}\0{sha256_file(item)}")
                    if len(entries) > MAX_TREE_FILES:
                        return {
                            **out,
                            "type": "dir",
                            "sha256": None,
                            "unpinned": f"more than {MAX_TREE_FILES} files",
                        }
            if unreadable:
                # A subtree the engine could not read has no identity: a change inside it would
                # go unseen, so the whole tree is reported as not covered.
                return {
                    **out,
                    "type": "dir",
                    "sha256": None,
                    "unpinned": f"{len(unreadable)} unreadable folder(s), first: {unreadable[0].filename}",
                }
            digest = hashlib.sha256("\n".join(sorted(entries)).encode("utf-8")).hexdigest()
            return {**out, "type": "dir", "sha256": digest, "files": len(entries)}
    except OSError as exc:
        return {**out, "type": "unreadable", "sha256": None, "unpinned": type(exc).__name__}
    return {**out, "type": "missing", "sha256": None, "unpinned": "path does not exist"}


def work_digests(manifest: dict[str, Any]) -> tuple[dict[str, str], str]:
    """Per-node and whole-block identity of the delivered work itself.

    Only content counts for the deliverable: the same bytes redelivered, handed in from another
    path, or judged against an edited criterion keep the same identity, so none of those reads
    as a repair. A declared file is identified by its path as well as its content.
    """

    def content(fp: dict[str, Any] | None, *, with_path: bool) -> dict[str, Any] | None:
        if fp is None:
            return None
        out = {"type": fp["type"], "sha256": fp["sha256"]}
        if with_path:
            out["path"] = fp.get("path") or fp.get("ref")
        return out

    def identity(n: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "link": content(n["link"], with_path=False),
            # Ordered by path: listing the same files in another order in plan.yaml is not a
            # change to the work.
            "files": sorted(
                (content(f, with_path=True) for f in n["declared_files"]),
                key=lambda f: str((f or {}).get("path")),
            ),
        }
        # Present only for deliveries that carry a handoff, so the identity of work delivered
        # before handoffs existed is unchanged. A handoff is where a rebuttal's evidence goes, so
        # a changed handoff is changed work.
        if n.get("handoff"):
            out["handoff"] = content(n["handoff"], with_path=False)
        return out

    per = {n["node"]: canonical_digest(identity(n)) for n in manifest["work"]}
    return per, canonical_digest(per)


def changed_inputs(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Names of the review inputs that differ between two manifests of the same gate."""
    if canonical_digest(before) == canonical_digest(after):
        return []
    names: list[str] = []
    for section in ("work", "boundaries"):
        old = {str(n.get("node") or n.get("ref")): n for n in before[section]}
        new = {str(n.get("node") or n.get("ref")): n for n in after[section]}
        names += [k for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)]
    docs = sorted(set(before["documents"]) | set(after["documents"]))
    names += [d for d in docs if before["documents"].get(d) != after["documents"].get(d)]
    if before["gate"] != after["gate"]:
        names.append("the gate's own definition")
    return names or ["the plan"]


def verify_env() -> dict[str, str]:
    """The environment a node's verify command runs in.

    A verify command gets the same result whoever asks: a delivery, `status`, or the snapshot
    taken to write the dashboard and current.md. `DAG_SNAPSHOT` marks that the engine is inside
    such a snapshot and must not reach a verify command: one that runs engine code (this
    engine's own test suite, for example) would behave differently under it and report a
    delivered node as failing. `DAG_VERIFYING` tells a nested engine call not to verify again.
    """
    env = {k: v for k, v in os.environ.items() if k != "DAG_SNAPSHOT"}
    env["DAG_VERIFYING"] = "1"
    return env


def delivery_cost(delivery: dict | None) -> dict[str, Any]:
    """A delivery's cost and where the figure came from, for every view of a run.

    The cost a session's own record states comes first. A gate's cost comes from its review
    receipt. A figure the dispatcher typed is used only when nothing was measured, is labelled as
    typed, and is kept in its own field so that no view adds it to measured spending.
    """
    out: dict[str, Any] = {"costUsd": None, "costBasis": None, "typedCostUsd": None}
    if not delivery:
        return out

    def number(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    raw = delivery.get("session")
    session: dict[str, Any] = raw if isinstance(raw, dict) else {}
    measured, typed = number(session.get("cost_usd")), number(delivery.get("cost_usd"))
    if delivery.get("review") and typed is not None:
        # A review's cost keeps the basis its launcher stated: a metered charge and a
        # list-price estimate of a subscription session, where nothing was charged, differ.
        basis = delivery.get("cost_basis") or "basis not recorded"
        return {
            **out,
            "costUsd": typed,
            "costBasis": f"from the review receipt ({basis})",
            "charged": "subscription" not in basis,
        }
    if measured is not None:
        basis = session.get("cost_basis") or "basis not stated"
        return {
            "costUsd": measured,
            "costBasis": f"measured ({basis})",
            "typedCostUsd": typed,
            "charged": "subscription" not in basis,
        }
    if typed is not None:
        return {"costUsd": None, "costBasis": "typed by the dispatcher", "typedCostUsd": typed}
    return out


def finding_covers(finding: dict, key: str) -> bool:
    """Whether a finding was raised against `key`: by name, or on a block whose review covered it."""
    if finding.get("node"):
        return finding["node"] == key
    return key in (finding.get("reviewed") or {})


def identity_gaps(manifest: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(blocking, uncovered): inputs under review that have no content identity.

    A review can certify only bytes the engine fingerprints at launch and again at completion.
    A declared file must have a digest or be absent (absence is rechecked like a digest). A
    deliverable without one (a URL, an oversized or unreadable tree) is tolerated only beside
    declared content and is then reported as not covered. A node with no fingerprinted content
    at all gives a review nothing it could certify.
    """
    blocking: list[str] = []
    uncovered: list[str] = []
    for n in manifest["work"]:
        files = n["declared_files"]
        blocking += [
            f"{n['node']}: declared file {f.get('path') or f['ref']} ({f.get('unpinned')})"
            for f in files
            if not f.get("sha256") and f.get("type") != "missing"
        ]
        link = n["link"]
        if link and not link.get("sha256"):
            label = (
                f"{n['node']}: deliverable {link.get('path') or link['ref']} "
                f"({link.get('unpinned')})"
            )
            if any(f.get("sha256") for f in files):
                uncovered.append(label)
            else:
                blocking.append(f"{label}, and it declares no file with content")
    return blocking, uncovered


class Plan:
    def __init__(self, path: Path, *, remote_read: bool = False):
        self.path = path.resolve()
        self.root = self.path.parent
        self.remote_read = remote_read or bool(os.environ.get("DAG_REMOTE_READ"))
        self.data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        self.title = self.data.get("title", "")
        self.owner = self.data.get("owner", "carlos")
        self.nodes: dict[str, dict] = self.data.get("nodes") or {}
        for node in self.nodes.values():
            node.setdefault("after", [])
            node.setdefault("files", [])
            node.setdefault("implements", [])
            node.setdefault("contracts", [])
        self.events = self._read_events()
        self._delivered: dict[str, bool] = {}
        self._contracts_cache: dict[str, Any] | None = None

    # --- cross-plan resolution & edges -----------------------------------

    def local_preds(self, key: str) -> list[str]:
        return [
            p
            for p in self.nodes.get(key, {}).get("after", [])
            if isinstance(p, str) and not p.startswith("plan://")
        ]

    def remote_preds(self, key: str) -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        for p in self.nodes.get(key, {}).get("after", []):
            if isinstance(p, str) and p.startswith("plan://"):
                parsed = parse_remote_ref(p)
                if parsed is not None:
                    out.append((p, parsed[0], parsed[1]))
        return out

    def resolve_remote_plan(self, slug: str) -> tuple["Plan" | None, str | None]:
        if not isinstance(slug, str) or not SLUG_RE.match(slug):
            return None, f"invalid plan slug {slug!r}"
        parent = self.root.parent.resolve()
        target = (parent / slug / "plan.yaml").resolve()
        if target.parent.parent != parent:
            return None, f"plan slug {slug!r} escapes sibling plan root"
        active_stack = _LOADING_STACK if _LOADING_STACK else [self.path]
        if target in active_stack:
            chain = [p.parent.name for p in active_stack] + [target.parent.name]
            return None, f"cross-plan cycle: {' -> '.join(chain)}"
        if not target.is_file():
            return None, f"missing remote plan {target}"
        if target in _PLAN_CACHE:
            return _PLAN_CACHE[target], None
        pushed_self = False
        if not _LOADING_STACK:
            _LOADING_STACK.append(self.path)
            pushed_self = True
        _LOADING_STACK.append(target)
        try:
            child = Plan(target, remote_read=True)
            # Trigger structural check while _LOADING_STACK is active to catch transitive cycles
            child_hard = child.structural()
            cycle_errs = [h for h in child_hard if "cross-plan cycle:" in h]
            if cycle_errs:
                return None, cycle_errs[0]
            _PLAN_CACHE[target] = child
            return child, None
        except Exception as exc:
            return None, f"unreadable remote plan {target}: {exc}"
        finally:
            _LOADING_STACK.pop()
            if pushed_self:
                _LOADING_STACK.pop()

    def remote_done(self, slug: str, rnode: str) -> bool:
        child, err = self.resolve_remote_plan(slug)
        if err or child is None or child.structural() or rnode not in child.nodes:
            return False
        return child.done(rnode)

    def subplan_sinks_done(self, key: str) -> bool:
        slug = self.nodes.get(key, {}).get("subplan", "")
        child, err = self.resolve_remote_plan(slug)
        if err or child is None or child.structural() or not child.nodes:
            return False
        sinks = [k for k in child.nodes if child.is_sink(k)]
        return bool(sinks) and all(child.done(s) for s in sinks)

    def ancestors(self, key: str) -> set[str]:
        out: set[str] = set()
        stack = list(self.local_preds(key))
        while stack:
            cur = stack.pop()
            if cur not in out and cur in self.nodes:
                out.add(cur)
                stack.extend(self.local_preds(cur))
        return out

    def descendants(self, key: str) -> set[str]:
        succ = self.successors()
        out: set[str] = set()
        stack = list(succ.get(key, []))
        while stack:
            cur = stack.pop()
            if cur not in out and cur in self.nodes:
                out.add(cur)
                stack.extend(succ.get(cur, []))
        return out

    def spec_requirements(self) -> list[str]:
        spec = self.root / "spec.md"
        if not spec.is_file():
            return []
        found = re.findall(r"\bREQ-[A-Z0-9-]+\b", spec.read_text(encoding="utf-8"))
        return list(dict.fromkeys(found))

    def pair_gaps(self) -> list[str]:
        pairs = self.root / "pairs.csv"
        if not pairs.is_file():
            return []
        found = re.findall(r"\bGAP-[A-Z0-9-]+\b", pairs.read_text(encoding="utf-8"))
        return list(dict.fromkeys(found))

    def contracts_map(self) -> dict[str, Any]:
        if self._contracts_cache is not None:
            return self._contracts_cache
        cfile = self.root / "contracts.yaml"
        if not cfile.is_file():
            self._contracts_cache = {}
            return self._contracts_cache
        raw = yaml.safe_load(cfile.read_text(encoding="utf-8")) or {}
        if isinstance(raw, dict) and isinstance(raw.get("contracts"), dict):
            self._contracts_cache = raw["contracts"]
        elif isinstance(raw, dict):
            self._contracts_cache = raw
        else:
            self._contracts_cache = {}
        return self._contracts_cache

    # --- the log ---------------------------------------------------------

    def _read_events(self) -> list[dict]:
        log = self.root / "runs.jsonl"
        if not log.exists():
            return []
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        events: list[dict] = []
        for idx, raw in enumerate(lines):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    events.append(parsed)
            except json.JSONDecodeError:
                if idx == len(lines) - 1:
                    # Ignore a torn trailing line written concurrently
                    continue
                raise
        return events

    def history(self, key: str) -> list[dict]:
        return [e for e in self.events if e.get("node") == key]

    def latest_delivery(self, key: str) -> dict | None:
        """The current delivery: the last one, unless a pushback came after it."""
        current = None
        for event in self.history(key):
            if event.get("event") == "deliver":
                current = event
            elif event.get("event") == "pushback":
                current = None
        return current

    def builder_of(self, key: str) -> str | None:
        """Return the agent identity responsible for the current live delivery of key."""
        delivery = self.latest_delivery(key)
        if not delivery:
            return None
        if delivery.get("agent") and delivery.get("agent") != "unknown":
            return str(delivery["agent"])
        last_claim_agent: str | None = None
        for event in self.history(key):
            if event is delivery:
                break
            if event.get("event") == "claim":
                ag = event.get("agent")
                last_claim_agent = str(ag) if ag and ag != "unknown" else None
        return last_claim_agent

    @staticmethod
    def _with_review_basis(hist: list[dict], delivery: dict | None) -> dict | None:
        """A gate's delivery with the cost basis its review recorded, for deliveries logged
        before the basis was copied onto the delivery itself."""
        if not delivery or not delivery.get("review") or delivery.get("cost_basis"):
            return delivery
        review = next(
            (e for e in hist if e.get("event") == "review" and e.get("review") == delivery.get("review")),
            None,
        )
        basis = (review or {}).get("cost_basis")
        return {**delivery, "cost_basis": basis} if basis else delivery

    def node_receipt(self, key: str) -> dict[str, Any]:
        """Derive execution and verification receipt dynamically from runs.jsonl."""
        hist = self.history(key)
        deliveries = [e for e in hist if e.get("event") == "deliver"]
        pushbacks = [e for e in hist if e.get("event") == "pushback"]
        latest = self.latest_delivery(key)
        ref = latest or (deliveries[-1] if deliveries else None)
        agent: str | None = None
        if ref is not None:
            raw_ag = ref.get("agent")
            if raw_ag and raw_ag != "unknown":
                agent = str(raw_ag)
            else:
                for ev in hist:
                    if ev is ref:
                        break
                    if ev.get("event") == "claim":
                        c_ag = ev.get("agent")
                        agent = str(c_ag) if c_ag and c_ag != "unknown" else None
        return {
            "node": key,
            "agent": agent,
            "repoRev": ref.get("repo_rev") if ref else None,
            "verifyCmd": self.nodes.get(key, {}).get("verify"),
            "verifyOkAtDelivery": ref.get("verify_ok") if ref else None,
            "verifyMs": ref.get("verify_ms") if ref else None,
            "rounds": len(deliveries),
            "pushbacks": len(pushbacks),
            "model": ref.get("model") if ref else None,
            "tokens": ref.get("tokens") if ref else None,
            **delivery_cost(self._with_review_basis(hist, ref)),
            "deliveredAt": latest.get("at") if latest else None,
            "handoff": latest.get("handoff") if latest else None,
            "harness": ref.get("harness") if ref else None,
            "effort": ref.get("effort") if ref else None,
            "session": ref.get("session") if ref else None,
        }

    def pushbacks_since_delivery(self, key: str) -> list[dict]:
        out: list[dict] = []
        for event in self.history(key):
            if event.get("event") == "deliver":
                out = []
            elif event.get("event") == "pushback":
                out.append(event)
        return out

    def claims(self) -> dict[str, dict]:
        live: dict[str, dict] = {}
        for event in self.events:
            ev_type = event.get("event")
            node_id = event.get("node")
            if not node_id:
                continue
            if ev_type == "claim":
                live[node_id] = event
            elif ev_type in {"deliver", "release"}:
                live.pop(node_id, None)
        return live

    # --- attempts and launched reviews -------------------------------------

    def claim_problem(self, key: str, token: str | None) -> str | None:
        """Why `token` does not hold the live claim on key; None when it does."""
        live = self.claims().get(key)
        digest = token_digest(token) if token else None
        if live is None:
            matched: str | None = None
            for event in self.history(key) if digest else []:
                kind = event.get("event")
                if kind == "claim" and event.get("token_sha256") == digest:
                    matched = attempt_of(event)
                elif matched and kind in {"deliver", "release"}:
                    how = "already delivered" if kind == "deliver" else "was released"
                    return f"attempt {matched} on {key} {how} and cannot act again"
            return f"{key} has no live claim; claim it first"
        if not digest:
            return f"{key} is claimed; this needs that claim's --token"
        if not live.get("token_sha256"):
            return (
                f"the live claim on {key} predates attempt tokens; release it with "
                f"`release {key} --attempt legacy` and claim again"
            )
        if not hmac.compare_digest(str(live["token_sha256"]), digest):
            return f"this token does not hold the live claim on {key}; another attempt does"
        return None

    def review_block(self, gate: str) -> list[str]:
        """Local ancestors a gate reviews: back to, and including, earlier gates and subplans."""
        block: set[str] = set()
        stack = list(self.local_preds(gate))
        while stack:
            cur = stack.pop()
            if cur in block or cur not in self.nodes:
                continue
            block.add(cur)
            if self.nodes[cur].get("kind") not in {"gate", "subplan"}:
                stack.extend(self.local_preds(cur))
        return [k for k in self.topo() if k in block]

    def review_manifest(self, gate: str) -> dict[str, Any]:
        """What a launched review of `gate` inspects, derived from the plan and the log.

        `work` is under review; `boundaries` (earlier gates, subplans, plan:// refs) are context.
        """
        alt = git_toplevel(self.root)
        work: list[dict[str, Any]] = []
        boundaries: list[dict[str, Any]] = []

        def remote(key: str) -> None:
            for raw_ref, slug, rnode in self.remote_preds(key):
                entry = {"ref": raw_ref, "done": self.remote_done(slug, rnode)}
                if entry not in boundaries:
                    boundaries.append(entry)

        for key in self.review_block(gate):
            node = self.nodes[key]
            kind = node.get("kind")
            if kind == "subplan":
                boundaries.append(
                    {"node": key, "kind": kind, "subplan": node.get("subplan"), "done": self.done(key)}
                )
                continue
            delivery = self.latest_delivery(key)
            identity = (
                {
                    f: delivery.get(f)
                    for f in ("at", "attempt", "agent", "link", "repo_rev", "verify_ok", "review")
                }
                if delivery
                else None
            )
            link = fingerprint(str(delivery.get("link", "")), self.root, alt) if delivery else None
            if kind == "gate":
                boundaries.append(
                    {"node": key, "kind": kind, "title": node.get("title"), "delivery": identity, "link": link}
                )
                continue
            entry: dict[str, Any] = {
                "node": key,
                "kind": kind,
                "title": node.get("title"),
                "done_when": node.get("done_when"),
                "brief": node.get("brief"),
                "verify": node.get("verify"),
                "implements": list(node.get("implements") or []),
                "contracts": list(node.get("contracts") or []),
                "delivery": identity,
                "link": link,
                "declared_files": [
                    fingerprint(str(f), self.root, alt) for f in node.get("files") or []
                ],
            }
            if delivery and delivery.get("handoff"):
                entry["handoff"] = fingerprint(str(delivery["handoff"]), self.root, alt)
            work.append(entry)
            remote(key)
        remote(gate)
        gnode = self.nodes[gate]
        return {
            "schema": "work-dag.review-inputs.v1",
            "plan": str(self.path),
            "gate": {
                "node": gate,
                "title": gnode.get("title"),
                "done_when": gnode.get("done_when"),
                "brief": gnode.get("brief"),
                "verify": gnode.get("verify"),
            },
            "work": work,
            "boundaries": boundaries,
            "documents": {
                name: fingerprint(name, self.root)
                for name in SEAL_DOCS
                if (self.root / name).is_file()
            },
        }

    def findings(self, gate: str) -> tuple[list[dict], list[dict]]:
        """(open, owner-resolved) findings of this gate's launched reviews since its last pass.

        A finding is raised by a `review` event with outcome `findings`, by the owner sending back
        this gate's delivered outcome, or by a downstream pushback that reopens work this gate had
        passed. Three things close one. A later review that passes closes every open finding. A
        later review that reports findings closes each reviewer's finding it does not raise
        again; the owner's findings and downstream ones wait for a pass. A `finding_resolved`
        event, recorded by the owner on evidence, closes the one it names. The engine launches a
        review only once every open finding's work has changed. Each finding keeps `reviewed`,
        the per-node identity of the work it was raised against. The second value returned lists
        findings closed without a pass, with who closed each and why.
        """
        open_: dict[str, dict] = {}
        resolved: list[dict] = []

        def raised(item: dict, ref: str, event: dict, source: str) -> dict:
            reviewed = event.get("work") or {}
            node = item.get("node")
            work_at = reviewed.get(node) if node else event.get("block_work")
            return {
                **item,
                "ref": ref,
                "work_at_finding": work_at,
                "reviewed": reviewed,
                "source": source,
                # For the owner's verdict on a gate outcome: every ancestor's work as it was
                # shown, so a defect upstream of an earlier gate can be reopened and repaired.
                "ancestor_work": event.get("ancestor_work") or {},
            }

        for event in self.history(gate):
            kind = event.get("event")
            if kind == "review" and event.get("outcome") == "findings":
                # A review is shown every open finding and told to raise again what is still
                # present, and it runs only once their work has changed. A reviewer's finding it
                # does not raise again is therefore one it found repaired or wrong. The owner's
                # own findings, and ones raised by a downstream pushback, wait for a pass.
                for ref in [r for r, f in open_.items() if f.get("source") == "review"]:
                    resolved.append(
                        {
                            **open_.pop(ref),
                            "resolution": "not raised again",
                            "reason": "a later review inspected the changed work and did not "
                            "raise this again",
                            "evidence": event.get("receipt"),
                            "by": event.get("review"),
                        }
                    )
                for item in event.get("findings") or []:
                    ref = f"{event.get('review')}#{item.get('id')}"
                    open_[ref] = raised(item, ref, event, "review")
            elif kind == "pushback" and event.get("cascade_from") and event.get("reopened"):
                # Work this gate had passed was reopened from downstream. The gate's next review
                # must know why, and must not run on the same bytes it already passed.
                ref = f"{event['reopened']}#UP"
                target = event["cascade_from"]
                item = {
                    "id": "UP",
                    "node": target if target in (event.get("work") or {}) else None,
                    "criterion": f"{event.get('by')} could not build on {target}",
                    "evidence": "the pushback recorded in runs.jsonl",
                    "summary": str(event.get("origin_reason") or event.get("reason") or ""),
                }
                open_[ref] = raised(item, ref, event, "downstream")
            elif kind == "pushback" and event.get("via") == "send-back" and event.get("send_back"):
                # The owner sent this gate's outcome back: a finding on the block as it was shown.
                ref = f"{event['send_back']}#PO"
                item = {
                    "id": "PO",
                    "node": None,
                    "criterion": f"{event.get('by')}'s verdict on the outcome shown "
                    f"(delivery attempt {event.get('delivery_attempt')})",
                    "evidence": str(event.get("evidence") or "the owner's statement"),
                    "summary": str(event.get("reason") or ""),
                }
                open_[ref] = raised(item, ref, event, "owner")
            elif kind == "review" and event.get("outcome") == "pass":
                open_.clear()
                resolved.clear()
            elif kind == "finding_resolved" and event.get("finding") in open_:
                resolved.append(
                    {
                        **open_.pop(event["finding"]),
                        "resolution": event.get("resolution"),
                        "reason": event.get("reason"),
                        "evidence": event.get("evidence"),
                        "by": event.get("by"),
                    }
                )
        return list(open_.values()), resolved

    # --- the owner's seal ---------------------------------------------------
    #
    # Planning with the owner and running the plan are different jobs. The task plan may change
    # while it runs; what the owner agreed to may not. A seal records that agreement: the release
    # documents, every outcome with its criterion, and every requirement. A run whose plan no
    # longer matches its seal stops dispatching until the promises are restored or the owner
    # seals the change.

    def promises(self) -> dict[str, Any]:
        succ = self.successors()
        return {
            "documents": {
                name: sha256_file(self.root / name)
                for name in SEAL_DOCS
                if (self.root / name).is_file()
            },
            "outcomes": {
                key: {
                    "done_when": " ".join(str(node.get("done_when") or "").split()),
                    "implements": sorted(node.get("implements") or []),
                }
                for key, node in self.nodes.items()
                if not succ[key]
            },
            "requirements": sorted(set(self.spec_requirements()) | set(self.pair_gaps())),
        }

    def seal(self) -> dict | None:
        return next((e for e in reversed(self.events) if e.get("event") == "seal"), None)

    def seal_required(self) -> bool:
        return self.data.get("seal") == "required"

    def seal_problems(self) -> list[str]:
        """How the plan now differs from what the owner sealed; empty when it matches or was
        never sealed."""
        sealed = self.seal()
        if sealed is None:
            return []
        was, now = sealed.get("promises") or {}, self.promises()
        out: list[str] = []
        for name, digest in (was.get("documents") or {}).items():
            current = now["documents"].get(name)
            if current is None:
                out.append(f"{name} was sealed and is now missing")
            elif current != digest:
                out.append(f"{name} changed after it was sealed")
        for key, promised in (was.get("outcomes") or {}).items():
            if key not in self.nodes:
                out.append(f"outcome {key} was removed")
            elif key not in now["outcomes"]:
                out.append(f"{key} is no longer an outcome: work was added after it")
            else:
                current = now["outcomes"][key]
                if current["done_when"] != promised.get("done_when"):
                    out.append(f"outcome {key}'s done condition changed")
                dropped = sorted(set(promised.get("implements") or []) - set(current["implements"]))
                if dropped:
                    out.append(f"outcome {key} no longer implements {', '.join(dropped)}")
        gone = sorted(set(was.get("requirements") or []) - set(now["requirements"]))
        if gone:
            out.append(f"requirement(s) removed: {', '.join(gone)}")
        return out

    def dispatch_refusal(self) -> str | None:
        """Why no work may be started or handed in on this plan now; None when it may."""
        problems = self.seal_problems()
        if problems:
            return (
                f"the plan no longer matches what {self.owner} sealed ({'; '.join(problems)}). "
                f"Restore it, or bring the change to {self.owner}, who seals it with `seal`. "
                "Nothing was changed"
            )
        if self.seal_required() and self.seal() is None:
            return (
                f"this plan waits for {self.owner}'s seal: the release it promises has not been "
                f"confirmed. {self.owner} runs `seal` after reading the release document. "
                "Nothing was changed"
            )
        return None

    # --- review rounds --------------------------------------------------------

    def review_cap(self, gate: str) -> int:
        """How many rounds of findings a gate may have before it goes to the owner: the gate's
        own `review_rounds`, else the plan's, else the engine's default."""
        for source in (self.nodes.get(gate) or {}, self.data):
            value = source.get("review_rounds")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return REVIEW_ROUND_CAP

    def review_rounds(self, gate: str) -> tuple[int, int]:
        """(rounds used, rounds allowed) since this gate last passed.

        A round is a review that reported findings. A pass starts the count again; a review that
        was incomplete or stale judged nothing and is not a round. The owner can allow more.
        """
        used, extra = 0, 0
        for event in self.history(gate):
            kind = event.get("event")
            if kind == "review" and event.get("outcome") == "pass":
                used, extra = 0, 0
            elif kind == "review" and event.get("outcome") == "findings":
                used += 1
            elif kind == "review_extension":
                extra += int(event.get("rounds") or 0)
        return used, self.review_cap(gate) + extra

    def at_review_limit(self, gate: str) -> bool:
        used, allowed = self.review_rounds(gate)
        return used >= allowed and bool(self.findings(gate)[0])

    def previous_file_index(self, gate: str) -> dict[str, str] | None:
        """The files the last review that reported findings inspected, from its receipt."""
        last = next(
            (
                e
                for e in reversed(self.history(gate))
                if e.get("event") == "review" and e.get("outcome") in {"findings", "pass"}
            ),
            None,
        )
        if not last or last.get("outcome") == "pass":
            return None
        try:
            index = json.loads(Path(str(last.get("receipt"))).read_text(encoding="utf-8")).get("file_index")
        except (OSError, ValueError):
            return None
        return index if isinstance(index, dict) else None

    def delivered_identity(self, key: str) -> str | None:
        """Identity of one node's current delivery: its link, declared files and handoff."""
        delivery = self.latest_delivery(key)
        node = self.nodes.get(key) or {}
        if not delivery or node.get("kind") == "subplan":
            return None
        alt = git_toplevel(self.root)
        link = fingerprint(str(delivery.get("link", "")), self.root, alt)
        return canonical_digest(
            {
                "link": [link.get("type"), link.get("sha256")],
                "files": sorted(
                    [str(f), fingerprint(str(f), self.root, alt).get("sha256")]
                    for f in node.get("files") or []
                ),
                "handoff": delivery.get("handoff_sha256"),
                "review": delivery.get("review"),
            }
        )

    def ancestor_identities(self, key: str) -> dict[str, str]:
        out = {a: self.delivered_identity(a) for a in self.ancestors(key)}
        return {a: digest for a, digest in out.items() if digest}

    def findings_against(self, key: str) -> list[dict]:
        """Open findings of downstream gates that name this node or cover it as part of a block."""
        out: list[dict] = []
        for gate in self.topo():
            if self.nodes[gate].get("kind") == "gate" and key in self.ancestors(gate):
                out += [{**f, "gate": gate} for f in self.findings(gate)[0] if finding_covers(f, key)]
        return out

    def accepted(self, key: str) -> bool:
        delivery = self.latest_delivery(key)
        if not delivery:
            return False
        after = False
        for event in self.history(key):
            if event is delivery:
                after = True
            elif after and event.get("event") == "accept":
                return True
        return False

    # --- derived facts ---------------------------------------------------

    def is_sink(self, key: str) -> bool:
        return not self.successors()[key]

    def all_preds_done(self, key: str) -> bool:
        return all(self.done(p) for p in self.local_preds(key)) and all(
            self.remote_done(slug, rnode) for _, slug, rnode in self.remote_preds(key)
        )

    def delivered(self, key: str) -> bool:
        if key not in self._delivered:
            node = self.nodes[key]
            if node.get("kind") == "subplan":
                self._delivered[key] = self.all_preds_done(key) and self.subplan_sinks_done(key)
                return self._delivered[key]
            delivery = self.latest_delivery(key)
            ok = (
                bool(delivery)
                and delivery.get("verify_ok") is not False
                and link_resolves(delivery["link"], self.root)
            )
            if (
                ok
                and node.get("verify")
                and not os.environ.get("DAG_VERIFYING")
                and not self.remote_read
            ):
                try:
                    proc = subprocess.run(
                        node["verify"],
                        shell=True,
                        cwd=self.root,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=VERIFY_TIMEOUT,
                        env=verify_env(),
                    )
                    ok = proc.returncode == 0
                except subprocess.TimeoutExpired:
                    ok = False
            self._delivered[key] = ok
        return self._delivered[key]

    def done(self, key: str) -> bool:
        node = self.nodes[key]
        if node.get("kind") == "subplan":
            return self.delivered(key)
        if not self.delivered(key):
            return False
        if node.get("kind") in {"input", "decision"} and node.get("owner") == self.owner:
            return True
        return self.accepted(key) if self.is_sink(key) else True

    def ready(self, key: str) -> bool:
        node = self.nodes[key]
        if node.get("kind") == "subplan":
            return False
        return (
            not self.done(key)
            and key not in self.claims()
            and not (self.is_sink(key) and self.delivered(key))
            and self.all_preds_done(key)
        )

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
        for key in self.nodes:
            for pred in self.local_preds(key):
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
            for pred in self.local_preds(key):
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
                    for pred in self.local_preds(key):
                        if pred in self.nodes:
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
            for pred in self.local_preds(key):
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
            if not isinstance(key, str) or not SLUG_RE.match(key):
                hard.append(
                    f"{key!r}: node id must match lowercase slug pattern ^[a-z0-9]+(?:-[a-z0-9]+)*$"
                )
            for field in REQUIRED:
                if not node.get(field):
                    hard.append(f"{key}: missing {field}")
            kind = node.get("kind")
            if kind and kind not in KINDS:
                hard.append(f"{key}: kind {kind!r} is not one of {sorted(KINDS)}")
            if kind in {"input", "decision"} and not node.get("owner"):
                hard.append(f"{key}: an {kind} needs an owner")
            if kind == "subplan":
                sub = node.get("subplan")
                if not sub or not isinstance(sub, str) or not SLUG_RE.match(sub):
                    hard.append(
                        f"{key}: subplan node requires a valid sibling slug in 'subplan'"
                    )
                else:
                    _, err = self.resolve_remote_plan(sub)
                    if err and "cross-plan cycle:" in err:
                        hard.append(f"{key}: {err}")
            elif node.get("subplan"):
                hard.append(f"{key}: 'subplan' attribute is only valid when kind is 'subplan'")
            for stray in ("status", "result", "link", "done_at", "doing_at"):
                if stray in node:
                    hard.append(
                        f"{key}: {stray!r} is state; it belongs in runs.jsonl, not the plan"
                    )
            for pred in node.get("after") or []:
                if not isinstance(pred, str):
                    hard.append(f"{key}: non-string predecessor {pred!r}")
                elif pred.startswith("plan://"):
                    parsed = parse_remote_ref(pred)
                    if parsed is None:
                        hard.append(
                            f"{key}: invalid cross-plan reference {pred!r} "
                            "(expected plan://<slug>#<node>)"
                        )
                    else:
                        _, err = self.resolve_remote_plan(parsed[0])
                        if err and "cross-plan cycle:" in err:
                            hard.append(f"{key}: {err}")
                elif pred not in self.nodes:
                    hard.append(f"{key}: comes after unknown node {pred!r}")
        if not hard:
            cycle = self.find_cycle()
            if cycle:
                hard.append("cycle: " + " -> ".join(cycle))
        return hard

    def check(self) -> tuple[list[str], list[str]]:
        hard = self.structural()
        soft: list[str] = []
        if hard:
            return hard, soft
        hard += [f"sealed release: {p}" for p in self.seal_problems()]
        if self.seal() is None:
            soft.append(
                f"waiting for {self.owner}'s seal: no work can be claimed until `seal` is run"
                if self.seal_required()
                else f"not sealed: {self.owner} never confirmed what this plan promises"
            )
        else:
            sealed = set((self.seal().get("promises") or {}).get("outcomes") or {})
            extra = sorted(k for k, v in self.successors().items() if not v and k not in sealed)
            if extra:
                soft.append(f"outcome(s) added after the seal, not confirmed by {self.owner}: {', '.join(extra)}")
        for key, node in self.nodes.items():
            verify = str(node.get("verify") or "").strip()
            if node.get("kind") == "task" and not self.done(key):
                if not verify:
                    soft.append(f"{key}: no verify command, so delivery checks only that the link opens")
                elif re.fullmatch(r"(test\s+-[sfe]\s+\S+|rg\s+-q\s+.+|grep\s+-q\s+.+)(\s*&&\s*(test\s+-[sfe]\s+\S+|rg\s+-q\s+.+|grep\s+-q\s+.+))*", verify):
                    soft.append(
                        f"{key}: verify only checks that a file or a string exists, not that the work behaves"
                    )
        succ = self.successors()
        reqs = self.spec_requirements()
        gaps = self.pair_gaps()
        c_map = self.contracts_map()
        has_contracts_file = (self.root / "contracts.yaml").is_file()
        covered: set[str] = set()
        for key, node in self.nodes.items():
            covered.update(node.get("implements") or [])
            for cname in node.get("contracts") or []:
                if not has_contracts_file:
                    hard.append(
                        f"{key}: declares contract {cname!r} but contracts.yaml is missing"
                    )
                elif cname not in c_map:
                    hard.append(
                        f"{key}: declares unknown contract {cname!r} not in contracts.yaml"
                    )
            if node.get("kind") == "subplan":
                sub = node.get("subplan", "")
                child, err = self.resolve_remote_plan(sub)
                if err:
                    soft.append(f"{key}: subplan {sub!r} unresolved ({err})")
                elif child is not None:
                    child_hard = child.structural()
                    if child_hard:
                        soft.append(
                            f"{key}: subplan {sub!r} has structural errors ({child_hard[0]})"
                        )
            for raw_ref, slug, rnode in self.remote_preds(key):
                child, err = self.resolve_remote_plan(slug)
                if err:
                    soft.append(f"{key}: remote dependency {raw_ref} unresolved ({err})")
                elif child is not None:
                    child_hard = child.structural()
                    if child_hard:
                        soft.append(
                            f"{key}: remote plan {slug!r} has structural errors ({child_hard[0]})"
                        )
                    elif rnode not in child.nodes:
                        soft.append(
                            f"{key}: remote node {rnode!r} not found in plan {slug!r}"
                        )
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
                    soft.append(
                        f"{key}: done_when points to an external ticket without a self-contained brief"
                    )
                if re.search(r"\b(see spec\.md|per R2ouk)\b", combined, re.IGNORECASE):
                    hard.append(
                        f"{key}: contains external pointer shorthand instead of a self-contained brief"
                    )
                if reqs and not self.is_sink(key) and not self.done(key):
                    if not (node.get("files") or []):
                        soft.append(f"{key}: task node in spec-driven plan has no declared files list")
                    if not (node.get("implements") or []):
                        soft.append(
                            f"{key}: task node in spec-driven plan has no declared implements list"
                        )
            if node.get("kind") != "subplan":
                delivery = self.latest_delivery(key)
                if delivery and not self.delivered(key):
                    soft.append(
                        f"{key}: its deliverable {delivery['link']} does not resolve "
                        "or its verify fails"
                    )
            if node.get("kind") == "gate":
                delivery = self.latest_delivery(key)
                if delivery and not delivery.get("review"):
                    soft.append(
                        f"{key}: gate was delivered without a launched-review receipt "
                        "(legacy or out-of-band); treat it as unreviewed"
                    )
                elif delivery:
                    passed = next(
                        (
                            e
                            for e in self.history(key)
                            if e.get("event") == "review"
                            and e.get("review") == delivery.get("review")
                            and e.get("outcome") == "pass"
                        ),
                        None,
                    )
                    receipt = Path(str(delivery.get("link", "")))
                    if not receipt.is_absolute():
                        receipt = self.root / receipt
                    if passed is None:
                        soft.append(
                            f"{key}: its delivery names review {delivery.get('review')}, "
                            "which has no passing review event"
                        )
                    elif not receipt.is_file() or sha256_file(receipt) != passed.get("receipt_sha256"):
                        soft.append(f"{key}: its review receipt is missing or changed since the review")
                open_count = len(self.findings(key)[0])
                if open_count:
                    soft.append(f"{key}: {open_count} open review finding(s)")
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


def log_event(root: Path, event: dict, *, refresh_dashboard: bool = True) -> None:
    event["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(root / "runs.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    clear_plan_cache()
    if refresh_dashboard:
        write_static_dashboard(root / "plan.yaml")


def save_plan(plan: Plan) -> None:
    text = yaml.safe_dump(plan.data, sort_keys=False, allow_unicode=True, width=100)
    fd, tmp = tempfile.mkstemp(dir=plan.root, prefix=".plan-", suffix=".yaml")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, plan.path)
    clear_plan_cache()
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
        tpl = (Path(__file__).resolve().parent / "dashboard.html").read_text(encoding="utf-8")
        payload = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
        html = tpl.replace("<script>", f"<script>window.__INITIAL_STATE__ = {payload};\n", 1)
        for name in ("index.html", "progress.html"):
            (path.parent / name).write_text(html, encoding="utf-8")
        (path.parent / "current.md").write_text(render_current(state, path), encoding="utf-8")
    except Exception:
        pass


def cost_label(node: dict, receipt: dict, session: dict) -> str:
    """A delivery's cost for the current view, with where the figure came from.

    The cost a session's own record states is shown first. A figure the dispatcher typed is
    shown only when nothing was measured, and says so: it never stands in for a measurement.
    """
    cost, typed = receipt.get("costUsd"), receipt.get("typedCostUsd")
    if isinstance(cost, (int, float)):
        return f"${cost:.2f} {receipt.get('costBasis') or ''}".strip()
    if isinstance(typed, (int, float)):
        return f"${typed:.2f} typed by the dispatcher"
    return ""


def render_current(state: dict, path: Path) -> str:
    """The current view of a run, for a reader who has seen none of it.

    It is derived from the same snapshot as the dashboard on every event, so it cannot drift from
    the log and no agent has to remember to write it. What needs the owner comes first.
    """
    nodes = state.get("nodes") or []
    owner = state.get("owner") or "the owner"
    cli = state.get("cli") or "dag.py <plan.yaml>"

    def label(n: dict) -> str:
        return f"**{n['title']}** (`{n['id']}`)"

    out = [
        f"# {state.get('title') or path.parent.name}: current view",
        "",
        "The engine rewrites this file from `plan.yaml` and `runs.jsonl` on every event. "
        "Do not edit it: change the plan or record an event instead.",
        "",
    ]
    if state.get("errors"):
        out += ["## The plan does not load", *[f"- {e}" for e in state["errors"]], ""]
        return "\n".join(out)
    total = len(nodes)
    done = sum(1 for n in nodes if n["state"] == "done")
    sinks = [n for n in nodes if n["sink"]]
    out += [
        f"{done} of {total} nodes are done. "
        f"{sum(1 for n in sinks if n['state'] == 'done')} of {len(sinks)} outcomes are accepted.",
        "",
    ]
    seal = state.get("seal")
    if seal:
        out += [
            f"{seal.get('by') or owner} sealed this release: {len(seal.get('outcomes') or [])} "
            f"outcome(s) and {seal.get('requirements') or 0} requirement(s). The task plan may "
            "change; those promises may not.",
            "",
        ]
    out.append(f"## Needs {owner}")
    if state.get("seal_problems"):
        out.append(
            f"- The plan no longer matches what {owner} sealed, so nothing can be dispatched: "
            f"{'; '.join(state['seal_problems'])}. Either the plan is restored, or {owner} "
            f"confirms the change with `{cli} seal`."
        )
    elif not seal and state.get("seal_required"):
        out.append(
            f"- Read the release document and seal it. No work starts before that: `{cli} seal "
            '--note "<your words>"`'
        )
    turn = [n for n in nodes if n["your_turn"]]
    for n in turn:
        if n.get("at_review_limit"):
            out.append(
                f"- Decide on {label(n)}. It has had {n.get('review_rounds')} review round(s), "
                f"its limit of {n.get('review_cap')}, and {len(n.get('findings') or [])} finding(s) "
                "are still open (listed below). No further review runs until you close them or "
                "allow more rounds."
            )
        elif n["state"] == "review":
            out.append(f"- Accept or send back {label(n)}. What was delivered: {n['link']}")
            if n.get("handoff"):
                out.append(f"  - Handoff: {n['handoff']}")
        else:
            out.append(f"- Do {label(n)}. Done when: {n['done_when'].strip()}")
        out += [f"  - {s['label']}: `{s['cmd']}`" for s in n.get("steps") or []]
    findings = [(n, f) for n in nodes for f in n.get("findings") or []]
    if not turn and not state.get("seal_problems") and (seal or not state.get("seal_required")):
        out.append(f"Nothing needs {owner} right now.")
    out.append("")
    if findings:
        out.append("## Open review findings")
        out += [
            f"- `{f['ref']}` on {f['node'] or 'the whole block'} (gate `{n['id']}`): {f['summary']}"
            for n, f in findings
        ]
        out += [
            "",
            f"The executor repairs these under the existing authorization. One that needs a "
            f"changed requirement comes to {owner} with evidence. A gate gets a limited number of "
            f"review rounds; at the limit it comes to {owner} with what is still open.",
            "",
        ]
    noted = [(n, note) for n in nodes for note in n.get("notes") or []]
    if noted:
        out.append("## Reviewer notes, not holding any gate")
        out += [
            f"- {note.get('severity')}, {note.get('node') or 'the block'} (gate `{n['id']}`): {note.get('summary')}"
            for n, note in noted
        ]
        out.append("")
    working = [n for n in nodes if n["state"] == "claimed"]
    out.append("## In progress")
    out += [f"- {label(n)}: attempt `{n.get('attempt')}` by {n.get('agent') or 'unknown'}" for n in working]
    if not working:
        out.append("Nothing is claimed.")
    out.append("")
    ready = [n for n in nodes if n["state"] == "ready" and not n["your_turn"]]
    out.append("## Ready to start")
    out += [
        f"- {label(n)}" + (" (a gate: run `review-gate`)" if n["kind"] == "gate" else "")
        for n in ready
    ]
    if not ready:
        out.append("Nothing is ready.")
    out.append("")
    blocked = [n for n in nodes if n["state"] == "blocked"]
    if blocked:
        out.append("## Waiting on other work")
        out += [f"- {label(n)} waits on: {', '.join(n.get('waits_on') or ['a subplan'])}" for n in blocked]
        out.append("")
    delivered = [n for n in nodes if n.get("link") and n["state"] in {"done", "review"}]
    if delivered:
        out.append("## Delivered")
        for n in delivered:
            r = n.get("receipt") or {}
            session = r.get("session") if isinstance(r.get("session"), dict) else {}
            used = [
                str(r.get("harness") or session.get("harness") or ""),
                str(r.get("model") or ""),
                f"effort {r['effort']}" if r.get("effort") else "",
                f"{session['output_tokens']} output tokens" if session.get("output_tokens") else "",
                cost_label(n, r, session),
                f"{r['rounds']} deliveries" if (r.get("rounds") or 0) > 1 else "",
                (
                    f"{r['pushbacks']} pushback{'s' if r['pushbacks'] != 1 else ''}"
                    if r.get("pushbacks")
                    else ""
                ),
            ]
            detail = ", ".join(u for u in used if u)
            out.append(f"- {label(n)}: {n['link']}" + (f" ({detail})" if detail else ""))
            if n.get("handoff"):
                out.append(f"  - Handoff: {n['handoff']}")
        out.append("")
    if state.get("warnings"):
        out += ["## Warnings from `check`", *[f"- {w}" for w in state["warnings"]], ""]
    out += [f"Engine commands start with: `{cli}`", ""]
    return "\n".join(out)


# --- verbs: each returns (exit code, text) -----------------------------------


def describe(plan: Plan, key: str) -> str:
    node = plan.nodes[key]
    owner = f" [{node['owner']}]" if node.get("owner") else ""
    sub = f" -> plan://{node['subplan']}" if node.get("kind") == "subplan" and node.get("subplan") else ""
    return f"{key} ({node['kind']}){owner}{sub}: {node['title']}"


def gate_note(plan: Plan, key: str, *, hint: bool = False) -> str:
    if plan.nodes[key].get("kind") != "gate":
        return ""
    count = len(plan.findings(key)[0])
    if plan.at_review_limit(key):
        return f"  [review limit reached with {count} open finding(s): {plan.owner} decides]"
    return ("  [run review-gate]" if hint else "") + (f"  [{count} open finding(s)]" if count else "")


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
        covered = {item for n in plan.nodes.values() for item in (n.get("implements") or [])}
        r_ok = sum(1 for r in reqs if r in covered)
        g_ok = sum(1 for g in gaps if g in covered)
        cov = f"; coverage: REQ {r_ok}/{len(reqs)}, GAP {g_ok}/{len(gaps)}"
    lines.append(f"ok: {len(plan.nodes)} nodes, {edges} edges; sinks: {', '.join(sinks)}{cov}")
    sealed = plan.seal()
    if sealed:
        promised = sealed.get("promises") or {}
        lines.append(
            f"sealed by {sealed.get('by')}: {len(promised.get('outcomes') or {})} outcome(s), "
            f"{len(promised.get('requirements') or [])} requirement(s); the plan matches its seal"
        )
    return 0, "\n".join(lines)


def do_ready(plan: Plan) -> tuple[int, str]:
    write_static_dashboard(plan.path)
    ready = [k for k in plan.topo() if plan.ready(k)]
    if ready:
        return 0, "\n".join(describe(plan, k) + gate_note(plan, k, hint=True) for k in ready)
    sinks = [k for k in plan.nodes if plan.is_sink(k)]
    if sinks and all(plan.done(s) for s in sinks):
        return 0, "finished: every sink is accepted"
    waiting = [s for s in sinks if plan.delivered(s) and not plan.done(s)]
    subplans = [
        f"{k} (subplan:{plan.nodes[k].get('subplan')})"
        for k in plan.topo()
        if plan.nodes[k].get("kind") == "subplan" and not plan.done(k) and plan.all_preds_done(k)
    ]
    claims = list(plan.claims())
    parts = ["nothing ready"]
    if claims:
        parts.append(f"claimed: {', '.join(claims)}")
    if subplans:
        parts.append(f"active subplans: {', '.join(subplans)}")
    if waiting:
        parts.append(f"waiting for {plan.owner}'s acceptance: {', '.join(waiting)}")
    return 0, "; ".join(parts)


def do_status(plan: Plan) -> tuple[int, str]:
    """Print the current view and refresh current.md and the static dashboard beside the plan."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import dashboard

    state = dashboard.snapshot(plan.path)
    write_static_dashboard(plan.path, state)
    return 0, render_current(state, plan.path)


def do_show(plan: Plan) -> tuple[int, str]:
    lines = []
    claims = plan.claims()
    for key in plan.topo():
        node = plan.nodes[key]
        after = f"  after: {', '.join(node['after'])}" if node["after"] else ""
        delivery = plan.latest_delivery(key)
        link = f"  -> {delivery['link']}" if delivery and plan.delivered(key) else ""
        receipt = plan.node_receipt(key)
        rounds = (
            f"  [r={receipt['rounds']}, pb={receipt['pushbacks']}]"
            if receipt["rounds"] or receipt["pushbacks"]
            else ""
        )
        claim = claims.get(key)
        held = f"  (attempt {attempt_of(claim)} by {claim.get('agent')})" if claim else ""
        if not claim and delivery and plan.is_sink(key) and plan.state(key) == "review":
            held = f"  (delivery attempt {attempt_of(delivery)})"
        lines.append(
            f"[{plan.state(key):7}] {describe(plan, key)}{after}{link}{rounds}{held}"
            f"{gate_note(plan, key)}"
        )
    lines.append("")
    for key in plan.nodes:
        if plan.is_sink(key):
            path = plan.critical_path(key)
            lines.append(f"critical path to {key}: {' -> '.join(path) if path else 'done'}")
    return 0, "\n".join(lines)


def do_brief(plan: Plan, key: str) -> tuple[int, str]:
    node = plan.nodes[key]
    succ = plan.successors()[key]
    receipt = plan.node_receipt(key)
    out = [f"# {node['title']}", ""]
    if plan.title:
        out += [f"Part of: {plan.title} (plan: {plan.path})", ""]
    if node.get("kind") == "subplan":
        sub = node.get("subplan", "")
        child, err = plan.resolve_remote_plan(sub)
        out += [
            "## Subplan Wrapper",
            f"Child plan slug: `{sub}` (`{plan.root.parent / sub / 'plan.yaml'}`)",
            f"Status: {'resolved' if child else f'unresolved ({err})'}",
            "Do not claim or deliver this node directly; execute leaf nodes in the child plan.",
            "",
        ]
    if node.get("implements"):
        out += ["## Implements", ", ".join(node["implements"]), ""]
    if node.get("files"):
        out += ["## Target files (exclusive write scope)", *[f"- `{f}`" for f in node["files"]], ""]
    if node.get("contracts"):
        c_map = plan.contracts_map()
        sliced = {name: c_map[name] for name in node["contracts"] if name in c_map}
        if sliced:
            dumped = yaml.safe_dump(sliced, sort_keys=False, allow_unicode=True, width=100).strip()
            out += ["## Contracts (1-hop slice)", "```yaml", dumped, "```", ""]
    out += ["## Done when", node["done_when"].strip(), ""]
    if node.get("brief"):
        out += ["## Context", node["brief"].strip(), ""]
    pushbacks = plan.pushbacks_since_delivery(key)
    if pushbacks:
        out.append("## Sent back")
        if receipt["pushbacks"] >= 3:
            out.append(
                f"> WARNING: max_rounds threshold reached ({receipt['pushbacks']} pushbacks). "
                "Escalate to a frontier reviewer or add an owner question node instead of "
                "repeating the same approach."
            )
        out += [f"- by {p['by']}: {p['reason']}" for p in pushbacks]
        out.append("")
    against = plan.findings_against(key)
    if against:
        out.append("## Review findings to repair")
        out += [
            f"- `{f['ref']}` (gate {f['gate']}{'' if f.get('node') else ', on the block as a whole'}): "
            f"{f['summary']} Criterion: {f['criterion']} Evidence: {f['evidence']}"
            for f in against
        ]
        out += [
            "A reviewer's finding closes when the delivered work changes and a later review does "
            f"not raise it again. One from {plan.owner}'s send-back, or from work reopened "
            f"downstream, closes when a review passes. {plan.owner} can resolve any finding on "
            "evidence. Redelivering the same bytes closes nothing. When a finding names a kind "
            "of mistake, repair every instance of it, not only the one it points at. "
            "If a finding is wrong, add the evidence that shows it (a reproduction, a test, the "
            "lines that handle it) to what you deliver; the next launched review decides.",
            "",
        ]
    local_p = plan.local_preds(key)
    remote_p = plan.remote_preds(key)
    if local_p or remote_p:
        out.append("## Builds on (open each one before you start)")
        for pred in local_p:
            if plan.nodes[pred].get("kind") == "subplan":
                sub = plan.nodes[pred].get("subplan", "")
                link = str(plan.root.parent / sub / "plan.yaml")
            else:
                delivery = plan.latest_delivery(pred)
                link = delivery["link"] if delivery else "no deliverable"
            out.append(f"- {describe(plan, pred)}: {link}")
        for raw_ref, slug, rnode in remote_p:
            child, _ = plan.resolve_remote_plan(slug)
            if child and rnode in child.nodes:
                rdeliv = child.latest_delivery(rnode)
                rlink = rdeliv["link"] if rdeliv else "no deliverable"
                out.append(f"- {raw_ref} ({child.nodes[rnode]['title']}): {rlink}")
            else:
                out.append(f"- {raw_ref}: unresolved remote deliverable")
        out += [
            "",
            (
                f"Defects in this block are reported by the launched review: `review-gate {key}` "
                "records findings, and an open finding lets "
                f"`pushback <id> --by {key} --reason \"...\"` reopen the node it names, or, for a "
                "finding on the block as a whole, each reviewed node whose work is unchanged."
                if node.get("kind") == "gate"
                else "If any local predecessor (or transitive ancestor) is missing, broken or not "
                f"what its title says, push it back with `pushback <id> --by {key} --token <claim "
                "token> --reason \"...\"` and stop. That reopens it and cascades to dependent "
                "intermediate nodes."
            ),
            "",
        ]
    if succ:
        out += ["## Unblocks"] + [f"- {describe(plan, s)}" for s in succ] + [""]
    claims = plan.claims()
    if key in claims:
        out += [
            "## Claimed",
            f"Claimed by `{claims[key].get('agent', 'unknown')}` "
            f"(attempt `{attempt_of(claims[key])}`).",
            "",
        ]
    elif not plan.ready(key):
        out += [
            "## Not ready",
            "This node is not ready (done, subplan wrapper, or waiting on a predecessor). Do not start it.",
            "",
        ]
    if node.get("kind") == "gate":
        open_f, resolved_f = plan.findings(key)
        out += [
            "## Gate rules",
            f"This gate completes only through `review-gate {key}`. The engine derives the inputs "
            f"from the plan and the log ({', '.join(plan.review_block(key)) or 'no local nodes'}), "
            "launches a read-only reviewer, keeps its receipt under `.receipts/`, and delivers the "
            "gate only on a successful run with a well-formed pass while its claim and inputs are "
            "unchanged. `claim` and `deliver` refuse gates: a reviewer name supplied by a caller "
            "establishes nothing.",
            "",
        ]
        if open_f or resolved_f:
            out.append("## Review findings")
            out += [
                f"- open `{f['ref']}` on {f.get('node') or 'the block'}: {f['summary']}"
                for f in open_f
            ]
            out += [
                f"- resolved `{f['ref']}` as {f.get('resolution')} by {f.get('by')}: {f.get('reason')}"
                for f in resolved_f
            ]
            out.append("")
        if plan.is_sink(key):
            out.append(
                f"This is an outcome: {plan.owner} accepts it or sends it back after its review passes."
            )
        return 0, "\n".join(out).rstrip()
    out += [
        "## Scope",
        "Finish everything the done condition needs, and nothing else. Work you find outside it "
        "goes under Open in your handoff, so the coordinator can add it as its own node. Run "
        "the checks that cover the files you wrote. Leave whole-repository suites, builds and "
        "end-to-end runs to the coordinator: other builders may be writing in the same checkout, "
        "so those results would not describe your work.",
        "",
    ]
    if node.get("kind") in HANDOFF_KINDS:
        where = handoff_default(
            plan.root,
            key,
            attempt_of(claims[key]) if key in claims else "<attempt id printed by claim>",
        )
        out += [
            "## Hand off",
            "Your result is the handoff file, not your reply. Write it before you finish, at:",
            "",
            f"`{where}`",
            "",
            "Write for a reader who has not seen your session and may be arriving from other "
            "work: full sentences, plain words, the key point first, no term you coined while "
            "working. Use these five sections, each with content:",
            "",
            "```markdown",
            HANDOFF_TEMPLATE.rstrip(),
            "```",
            "",
            "Then reply with one line that names the handoff file. The engine refuses a delivery "
            "whose handoff is missing, has an empty section, or still holds the template text.",
            "",
        ]
    out += [
        "## Deliver",
        f"Hand in a link to the deliverable itself: `deliver {key} --link <path or URL> --token "
        "<claim token>`. The "
        "link must open the work (a file, a commit, a page), not a note about it. A missing or "
        "dead link is not done. Add `--session <transcript path or session id> --harness "
        "<claude-code|codex|agy|agent-sdk>` so the engine measures what the work used.",
    ]
    if node.get("verify"):
        out.append(
            f"Coordinator verification check (run externally on deliver, from {plan.root}): `{node['verify']}`"
        )
    if plan.is_sink(key):
        out.append(f"This is an outcome: {plan.owner} accepts it or sends it back after you deliver.")
    return 0, "\n".join(out)


def do_claim(plan: Plan, key: str, agent: str) -> tuple[int, str]:
    with locked(plan.root):
        clear_plan_cache()
        plan = Plan(plan.path)
        node = plan.nodes[key]
        if node.get("kind") == "subplan":
            return (
                1,
                f"{key} is a subplan ({node.get('subplan')}); claim ready nodes in the child plan instead",
            )
        if key in plan.claims():
            return 1, f"{key} is already claimed by {plan.claims()[key].get('agent')}"
        refusal = plan.dispatch_refusal()
        if refusal:
            return 1, refusal
        if not plan.ready(key):
            return 1, f"{key} is not ready ({plan.state(key)})"
        agent_norm = (agent or "").strip()
        if node.get("kind") == "gate":
            return (
                1,
                f"{key} is a gate: only `review-gate {key}` claims and completes it, by launching "
                "the reviewer itself. A name passed to claim cannot establish an independent review",
            )
        token, attempt, digest = new_attempt()
        log_event(
            plan.root,
            {
                "event": "claim",
                "node": key,
                "agent": agent_norm or "unknown",
                "attempt": attempt,
                "token_sha256": digest,
            },
        )
    return 0, (
        f"claimed {describe(plan, key)} for {agent_norm or 'unknown'}\n"
        f"attempt: {attempt}\n"
        f"token: {token}\n"
        "Pass --token to deliver, release or push back from this claim. It is shown once; only "
        "its hash is stored."
    )


def session_usage(ref: str, harness: str | None = None) -> dict[str, Any]:
    """What a worker's own session record says it used. Never raises: an unreadable or unknown
    record yields `usage_source: unknown`, which is a different fact from zero."""
    try:
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import usage

        return usage.measure(ref, harness)
    except Exception as exc:  # measurement must not decide whether work is delivered
        return {
            "ref": ref,
            "harness": harness,
            "usage_source": "unknown",
            "error": f"{type(exc).__name__}: {exc}",
        }


def run_verify(plan: Plan, key: str) -> tuple[bool, int, str]:
    """Run a node's verify command from the plan folder: (ok, milliseconds, error tail)."""
    verify_cmd = plan.nodes[key].get("verify")
    if not verify_cmd:
        return True, 0, ""
    t0 = time.monotonic()
    err = ""
    try:
        proc = subprocess.run(
            verify_cmd,
            shell=True,
            cwd=plan.root,
            capture_output=True,
            text=True,
            timeout=VERIFY_TIMEOUT,
            env=verify_env(),
        )
        ok = proc.returncode == 0
        if not ok:
            err = (proc.stderr or proc.stdout or "").strip()[-600:]
    except subprocess.TimeoutExpired:
        ok, err = False, "verify command timed out"
    return ok, int(round((time.monotonic() - t0) * 1000)), err


def do_deliver(
    plan: Plan,
    key: str,
    link: str,
    note: str | None,
    *,
    token: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    tokens: int | None = None,
    cost_usd: float | None = None,
    handoff: str | None = None,
    session: str | None = None,
    harness: str | None = None,
    effort: str | None = None,
) -> tuple[int, str]:
    kind = plan.nodes[key].get("kind")
    if kind == "subplan":
        return 1, f"{key} is a subplan and completes automatically when its child sinks are done"
    if kind == "gate":
        return (
            1,
            f"{key} is a gate: generic delivery cannot complete it. Run `review-gate {key}`; a "
            "launched review that passes delivers the gate with its receipt",
        )
    # The live claim is checked here, before the expensive checks, and again under the lock.
    clear_plan_cache()
    before = Plan(plan.path)
    problem = before.claim_problem(key, token)
    if problem:
        return 1, f"{problem}; nothing was delivered"
    broken = before.seal_problems()
    if broken:
        return 1, before.dispatch_refusal() or "the plan no longer matches its seal"
    if not link_resolves(link, plan.root):
        return 1, f"{link} does not resolve; nothing was delivered"
    handoff_ref: str | None = None
    if kind in HANDOFF_KINDS or handoff:
        attempt_id = attempt_of(before.claims()[key])
        handoff_file = Path(os.path.expanduser(handoff)) if handoff else handoff_default(
            plan.root, key, attempt_id
        )
        if not handoff_file.is_absolute():
            handoff_file = plan.root / handoff_file
        problem = handoff_problem(handoff_file)
        if problem:
            return (
                1,
                f"{problem}; nothing was delivered. The worker writes its handoff to "
                f"{handoff_default(plan.root, key, attempt_id)} with the sections "
                f"{', '.join(HANDOFF_SECTIONS)} (`brief {key}` shows the template); a chat reply "
                "is not a handoff",
            )
        try:
            handoff_ref = str(handoff_file.resolve().relative_to(plan.root.resolve()))
        except ValueError:
            handoff_ref = str(handoff_file)
    usage = session_usage(session, harness) if session else None

    verify_ok, verify_ms, verify_err = run_verify(plan, key)
    repo_rev = git_head_rev(plan.root)

    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        problem = fresh.claim_problem(key, token)
        if problem:
            return (
                1,
                f"{problem}; the claim changed while {key} was being verified, so nothing was "
                "delivered",
            )
        # Verification takes time, and a verify command or another worker can change files while
        # it runs. The seal and the handoff are checked again here, under the lock, so what is
        # logged is what was true at the moment of delivery.
        if fresh.seal_problems():
            return 1, f"{fresh.dispatch_refusal()}. It changed while {key} was being verified"
        if handoff_ref:
            problem = handoff_problem(plan.root / handoff_ref)
            if problem:
                return (
                    1,
                    f"{problem}; it changed while {key} was being verified, so nothing was "
                    "delivered",
                )
        live = fresh.claims()[key]
        claimed_agent = live.get("agent")
        resolved_agent = (
            agent
            if (agent and agent != "unknown")
            else (claimed_agent if claimed_agent and claimed_agent != "unknown" else None)
        )
        ev: dict[str, Any] = {
            "event": "deliver",
            "node": key,
            "link": link,
            "note": note or "",
            "agent": resolved_agent,
            "attempt": attempt_of(live),
            "repo_rev": repo_rev,
            "verify_ok": verify_ok,
            "verify_ms": verify_ms,
        }
        if handoff_ref:
            ev["handoff"] = handoff_ref
            ev["handoff_sha256"] = sha256_file(plan.root / handoff_ref)
        if harness:
            ev["harness"] = harness
        if effort:
            ev["effort"] = effort
        if usage is not None:
            # Measured from the session's own record. Numbers a dispatcher types are kept apart
            # below and never overwrite these.
            ev["session"] = usage
            ev.setdefault("harness", usage.get("harness"))
            if model is None and usage.get("model"):
                model = usage["model"]
        if model is not None:
            ev["model"] = model
        if tokens is not None:
            ev["tokens"] = int(tokens)
        if cost_usd is not None:
            ev["cost_usd"] = float(cost_usd)
        log_event(plan.root, ev)

    plan = Plan(plan.path)
    plan._delivered[key] = bool(verify_ok)
    if not verify_ok:
        detail = f"\n{verify_err}" if verify_err else ""
        return 1, f"{key}: delivered {link}, but its verify fails, so it is not done{detail}"
    lines = [f"delivered {key}: {link}"]
    if plan.is_sink(key):
        lines.append(f"waiting for {plan.owner}'s acceptance")
    lines += [f"now ready: {describe(plan, s)}" for s in plan.successors()[key] if plan.ready(s)]
    return 0, "\n".join(lines)


def unrepaired_findings(
    plan: Plan, gate: str, manifest: dict[str, Any] | None = None
) -> list[dict]:
    """Open findings whose reviewed work is byte-identical to when they were raised."""
    open_, _ = plan.findings(gate)
    if not open_:
        return []
    per, block = work_digests(manifest or plan.review_manifest(gate))
    now = plan.ancestor_identities(gate)

    def unchanged(f: dict) -> bool:
        if (per.get(f["node"]) if f.get("node") else block) != f["work_at_finding"]:
            return False
        # The owner's verdict covered everything the outcome rests on. A repair above an
        # earlier gate leaves this gate's own block as it was, and is still a repair.
        shown = f.get("ancestor_work") or {}
        return not any(now.get(a) != digest for a, digest in shown.items())

    return [f for f in open_ if unchanged(f)]


def do_pushback(
    plan: Plan, key: str, by: str, reason: str, token: str | None = None
) -> tuple[int, str]:
    with locked(plan.root):
        clear_plan_cache()
        plan = Plan(plan.path)
        if by not in plan.nodes:
            return 1, f"unknown downstream node {by!r}"
        if key not in plan.nodes:
            return 1, f"unknown target node {key!r}"
        if key not in plan.ancestors(by):
            return (
                1,
                f"{by} does not depend on {key} (directly or transitively); "
                "only a downstream node can push back",
            )
        if plan.nodes[key].get("kind") == "subplan":
            return 1, f"{key} is a subplan wrapper; push back specific leaf nodes in the child plan"
        target = plan.latest_delivery(key)
        if target is None:
            return 1, f"{key} has no live delivery to push back"
        # A pushback acts for the current attempt on `by`. A gate has no caller-held claim: it
        # acts on an open finding, and only against work that finding was raised on, as reviewed.
        if plan.nodes[by].get("kind") == "gate":
            # The comparison is per node, so one finding on the block as a whole reopens each
            # reviewed node that needs repair. A node delivered changed since the review, or one
            # that review never covered, is newer than the finding and stays as it is.
            per, _ = work_digests(plan.review_manifest(by))
            open_findings = plan.findings(by)[0]
            covering = [f for f in open_findings if finding_covers(f, key)]
            backing = [
                f
                for f in covering
                if per.get(key) and per[key] == (f.get("reviewed") or {}).get(key)
            ]
            if not backing:
                # The owner sent back this gate's outcome. That verdict reaches every ancestor
                # as it was shown, including work above an earlier gate.
                current = plan.delivered_identity(key)
                upstream = [
                    f
                    for f in open_findings
                    if f.get("source") == "owner"
                    and current
                    and (f.get("ancestor_work") or {}).get(key) == current
                ]
                if upstream:
                    covering, backing = upstream, upstream
                    per = {**per, key: current}
            if not backing:
                why = (
                    f"{key}'s delivered work has changed since "
                    f"{', '.join(f['ref'] for f in covering)} was raised, so that finding no "
                    f"longer reopens it; `review-gate {by}` reviews the changed work"
                    if covering
                    else f"no open finding of {by} covers {key}; `review-gate {by}` produces "
                    "findings"
                )
                return (
                    1,
                    f"{by} is a gate: it pushes back {key} only on an open finding raised against "
                    f"{key}'s current work, and {why}. Nothing was reopened",
                )
            authority: dict[str, Any] = {
                "findings": [f["ref"] for f in backing],
                "reviewed_work": per[key],
            }
        else:
            problem = plan.claim_problem(by, token)
            if problem:
                return 1, f"pushback by {by} acts through its live claim: {problem}; nothing was reopened"
            authority = {"attempt": attempt_of(plan.claims()[by])}
        authority["delivery_attempt"] = attempt_of(target)

        desc = plan.descendants(key)
        anc_by = plan.ancestors(by)
        intermediate = [m for m in plan.topo() if m in (desc & anc_by)]
        # A gate in between had passed the work now being reopened. Record what it passed, taken
        # before anything is reopened, so the reason reaches its next review as a finding and
        # that review cannot run on the same bytes.
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        passed: dict[str, tuple[dict[str, str], str]] = {
            mid: work_digests(plan.review_manifest(mid))
            for mid in intermediate
            if plan.nodes[mid].get("kind") == "gate" and plan.latest_delivery(mid) is not None
        }

        log_event(
            plan.root,
            {"event": "pushback", "node": key, "by": by, "reason": reason, **authority},
            refresh_dashboard=False,
        )
        cascaded: list[str] = []
        for mid in intermediate:
            if plan.nodes[mid].get("kind") != "subplan" and plan.latest_delivery(mid) is not None:
                cascade: dict[str, Any] = {
                    "event": "pushback",
                    "node": mid,
                    "by": by,
                    "cascade_from": key,
                    "reason": f"cascade from {key}: {reason}",
                    # Which delivery this reopens, so the reopening can be attributed to it.
                    "delivery_attempt": attempt_of(plan.latest_delivery(mid) or {}),
                }
                if mid in passed:
                    cascade["origin_reason"] = reason
                    cascade["reopened"] = f"reopened-{mid}-{stamp}-{canonical_digest([key, by, reason])[:6]}"
                    cascade["work"], cascade["block_work"] = passed[mid]
                log_event(plan.root, cascade, refresh_dashboard=False)
                cascaded.append(mid)

        live_claims = Plan(plan.path).claims()
        release_targets: list[str] = []
        for cand in [by, *[n for n in plan.topo() if n in desc]]:
            if cand in live_claims and cand not in release_targets:
                release_targets.append(cand)
        for later in release_targets:
            log_event(
                plan.root,
                {
                    "event": "release",
                    "node": later,
                    "note": f"waiting on {key}: {reason}",
                    "attempt": attempt_of(live_claims[later]),
                    "via": "pushback",
                },
                refresh_dashboard=False,
            )
        write_static_dashboard(plan.path)

    msg = f"{key} reopened by {by}: {reason}"
    if cascaded:
        msg += f" (cascaded to: {', '.join(cascaded)})"
    return 0, msg


def do_release(
    plan: Plan,
    key: str,
    note: str | None,
    *,
    token: str | None = None,
    attempt: str | None = None,
) -> tuple[int, str]:
    """End the live claim. Its holder passes the token; a dispatcher recovering a claim whose
    holder is gone names the live attempt id. Either way an outdated identity is refused."""
    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        live = fresh.claims().get(key)
        if live is None:
            return 1, f"{key} is not claimed; nothing was released"
        live_attempt = attempt_of(live)
        if token:
            problem = fresh.claim_problem(key, token)
            if problem:
                return 1, f"{problem}; nothing was released"
            via = "token"
        elif attempt:
            if attempt != live_attempt:
                return (
                    1,
                    f"attempt {attempt} is not the live claim on {key}; another attempt holds it "
                    "and nothing was released",
                )
            via = "attempt"
        else:
            return (
                1,
                f"release needs the claim's --token, or --attempt <id> when a dispatcher recovers "
                f"a claim whose holder is gone (`show` lists attempt ids); nothing was released",
            )
        log_event(
            plan.root,
            {"event": "release", "node": key, "note": note or "", "attempt": live_attempt, "via": via},
        )
    return 0, f"released {key} undelivered (attempt {live_attempt})"


def do_review(plan: Plan) -> tuple[int, str]:
    waiting = [
        k
        for k in plan.topo()
        if plan.is_sink(k)
        and plan.nodes[k].get("kind") != "subplan"
        and plan.delivered(k)
        and not plan.accepted(k)
    ]
    if not waiting:
        return 0, "nothing waiting for acceptance"
    lines: list[str] = []
    for k in waiting:
        delivery = plan.latest_delivery(k) or {}
        shown = attempt_of(delivery)
        lines += [
            describe(plan, k),
            f"  {delivery.get('link')}",
            f"  delivery attempt {shown}; {plan.owner} decides, on the CLI:",
            f"    accept {k} --attempt {shown}",
            f"    send-back {k} --attempt {shown} --reason \"<what is wrong>\"",
        ]
    return 0, "\n".join(lines)


def do_accept(
    plan: Plan,
    key: str,
    attempt: str | None = None,
    note: str | None = None,
    run_by: str | None = None,
) -> tuple[int, str]:
    """The owner accepts a delivered outcome (people only). `attempt`, when given, names the
    delivery that was shown: a different current delivery is not accepted in its place. `note`
    keeps the owner's words; `run_by` says who typed the command when the owner delegated it."""
    if not plan.is_sink(key):
        return 1, f"{key} is not an outcome; its successors accept it by building on it"
    if plan.nodes[key].get("kind") == "subplan":
        return 1, f"{key} is a subplan sink; accept the outcomes in its child plan instead"
    if not plan.delivered(key):
        return 1, f"{key} has no deliverable that resolves; nothing to accept"
    with locked(plan.root):
        clear_plan_cache()
        delivery = Plan(plan.path).latest_delivery(key)
        if delivery is None:
            return 1, f"{key} was reopened and has no live delivery; nothing was accepted"
        shown = attempt_of(delivery)
        if attempt and attempt != shown:
            return (
                1,
                f"attempt {attempt} is not {key}'s current delivery (attempt {shown}): a "
                "different result is delivered than the one named, so nothing was accepted",
            )
        event: dict[str, Any] = {
            "event": "accept",
            "node": key,
            "by": plan.owner,
            "delivery_attempt": shown,
        }
        if (note or "").strip():
            event["note"] = (note or "").strip()
        if run_by and run_by != "unknown":
            event["run_by"] = run_by
        log_event(plan.root, event)
    return 0, f"accepted {key} (delivery attempt {shown})"


def do_send_back(
    plan: Plan, key: str, attempt: str | None, reason: str | None, link: str | None = None
) -> tuple[int, str]:
    """The owner sends a delivered outcome back for rework (people only; not on MCP).

    It names the attempt whose delivery was shown, so a send-back that arrives after a newer
    result was delivered reopens nothing. It reopens the outcome only. Affected predecessors are
    reopened from there by the executor: through the outcome's next claim, or, for a gate,
    through the finding this records against the block as it was shown.
    """
    node = plan.nodes[key]
    if node.get("kind") == "subplan":
        return 1, f"{key} is a subplan sink; send back the outcomes in its child plan instead"
    if not plan.is_sink(key):
        return (
            1,
            f"{key} is not an outcome; a downstream node's claim or a gate finding pushes it back",
        )
    if not (reason or "").strip():
        return 1, "send-back needs --reason: the owner's words on what is wrong"
    if not attempt:
        return 1, "send-back needs --attempt: the delivery that was shown (`review` lists it)"
    if link and not link_resolves(link, plan.root):
        return 1, f"evidence {link!r} does not resolve; nothing was reopened"
    is_gate = node.get("kind") == "gate"
    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        delivery = fresh.latest_delivery(key)
        if delivery is None:
            return (
                1,
                f"{key} has no live delivery: it was already sent back or reopened, so nothing "
                "changed",
            )
        shown = attempt_of(delivery)
        if attempt != shown:
            return (
                1,
                f"attempt {attempt} is not {key}'s current delivery (attempt {shown}): a newer "
                "result replaced the one named, so nothing was reopened",
            )
        if fresh.accepted(key):
            return (
                1,
                f"{key} is accepted and its acceptance stands; add follow-up work with "
                f"`add <id> --after {key}` instead. Nothing was reopened",
            )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        ref = f"send-back-{key}-{stamp}-{shown[:6]}"
        event: dict[str, Any] = {
            "event": "pushback",
            "node": key,
            "by": fresh.owner,
            "via": "send-back",
            "send_back": ref,
            "delivery_attempt": shown,
            "delivery_at": delivery.get("at"),
            "reason": (reason or "").strip(),
        }
        if link:
            event["evidence"] = link
            event["evidence_identity"] = fingerprint(link, plan.root)
        if is_gate:
            event["work"], event["block_work"] = work_digests(fresh.review_manifest(key))
            # The owner judged the whole outcome, so the defect may lie above an earlier gate.
            event["ancestor_work"] = fresh.ancestor_identities(key)
        log_event(plan.root, event)
    lines = [f"{key} sent back by {fresh.owner} (delivery attempt {shown}): {event['reason']}"]
    if is_gate:
        lines.append(
            f"recorded as finding {ref}#PO on the block: `pushback <node> --by {key} --reason "
            f"\"...\"` reopens each reviewed node that needs repair, and `review-gate {key}` runs "
            "once that work has changed"
        )
    else:
        lines.append(
            f"{key} is open again: claim it to rework it. If the defect is upstream, that claim's "
            f"token reopens the predecessor with `pushback <ancestor> --by {key} --token <token> "
            "--reason \"...\"`, which cascades through the nodes and gates in between"
        )
    return 0, "\n".join(lines)


# --- launched gate reviews ---------------------------------------------------

REVIEW_DEFAULTS: dict[str, Any] = {
    # What runs the reviewer. `claude-code` and `codex` are the CLIs on their signed-in
    # subscriptions; `agent-sdk` is the Agent SDK on a metered API key from 1Password.
    "harness": "claude-code",
    "model": "claude-fable-5-2",
    "effort": "high",
    # The configuration the reviewer was evaluated under (eval run `cc-fable-high`): its two
    # cases used about $4 each at list price and up to eight minutes. A tighter budget would end
    # a real review before its verdict and leave the gate incomplete.
    "max_turns": 40,
    "max_budget_usd": 8.0,
    "timeout_s": 1500.0,
}
RESOLUTIONS = ("repaired", "invalid", "requirement-change")
VERDICT_BLOCK_RE = re.compile(r"```json\s*\n(.*?)\n\s*```", re.DOTALL)

# Review has to converge. An agent that builds and an agent that reviews can keep each other busy
# without end: every repair adds code, and a careful reviewer finds something in it. These limits
# follow what the Claude Code team reported after one of their changes went through more than
# fifty rounds (https://claude.dev/blog/solving-code-review-at-anthropic/): a cap on rounds, later
# rounds that look at what changed, findings sorted by how much they matter, and a defect
# reported as its class so that every instance is repaired at once.
REVIEW_ROUND_CAP = 3
SEVERITIES = ("important", "nit", "pre-existing")


def review_system_prompt(harness: str) -> str:
    """What the reviewer is told about itself. It differs by harness because what the reviewer
    can do differs: Claude Code gets three file tools confined to the given folders; Codex runs
    in a read-only sandbox with a shell."""
    tools = (
        "You run in a read-only sandbox: you can read files and run commands that only read, and "
        "you cannot change anything. Read the files named in the review; leave the rest of the "
        "machine alone."
        if harness == "codex"
        else "Your tools are read-only (Read, Grep, Glob)."
    )
    return (
        "You are an independent reviewer launched by the work-dag engine for one gate. You did "
        f"not build this work. {tools} Inspect the actual files, never a summary of them, and do "
        "not praise. For each claim, say whether you observed it directly or could not establish "
        "it; a claim you could not establish is never reported as verified."
    )


REVIEW_SYSTEM_PROMPT = review_system_prompt("claude-code")


def _council():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import council

    return council


def default_review_launcher(**kwargs: Any) -> dict[str, Any]:
    """The existing council seam: one read-only session whose tools are fixed in council.py."""
    return _council().launch_review(**kwargs)


def parse_verdict(
    text: str, review_id: str, reviewable: list[str]
) -> tuple[dict[str, Any] | None, str | None]:
    """The reviewer's verdict, or why its output is not a well-formed one."""
    blocks = VERDICT_BLOCK_RE.findall(text or "")
    if not blocks:
        return None, "no fenced json verdict block"
    try:
        doc = json.loads(blocks[-1])
    except json.JSONDecodeError as exc:
        return None, f"verdict block is not valid JSON ({exc.msg})"
    if not isinstance(doc, dict):
        return None, "verdict block is not a JSON object"
    if doc.get("review") != review_id:
        return None, f"verdict names review {doc.get('review')!r}, not {review_id!r}"
    verdict, findings = doc.get("verdict"), doc.get("findings")
    if verdict not in ("pass", "findings"):
        return None, f"verdict must be 'pass' or 'findings', not {verdict!r}"
    if not isinstance(findings, list):
        return None, "findings must be a list"
    if verdict == "findings" and not findings:
        return None, "a findings verdict needs at least one finding"
    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(findings, 1):
        if not isinstance(item, dict):
            return None, f"finding {idx} is not an object"
        fid = item.get("id")
        if not isinstance(fid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", fid) or fid in seen:
            return None, f"finding {idx} needs a unique short id"
        seen.add(fid)
        node = item.get("node")
        if node is not None and node not in reviewable:
            return None, f"finding {fid} names {node!r}, which is not a node under review"
        # A finding with no severity is important: that is what every finding meant before
        # severities existed, and the safe reading of a reviewer that left it out.
        severity = str(item.get("severity") or "important").strip().lower()
        if severity not in SEVERITIES:
            return None, f"finding {fid} has severity {severity!r}; use one of {', '.join(SEVERITIES)}"
        entry: dict[str, Any] = {"id": fid, "node": node, "severity": severity}
        for field in ("criterion", "evidence", "summary"):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                return None, f"finding {fid} is missing {field}"
            entry[field] = value.strip()
        clean.append(entry)
    unverified = doc.get("not_established") or []
    if not isinstance(unverified, list) or not all(isinstance(x, str) for x in unverified):
        return None, "not_established must be a list of strings"
    # Only an important finding holds a gate open. A reviewer that writes "findings" over nits
    # alone has passed the work, and the engine reads it so. One that writes "pass" beside an
    # important finding has said two things at once, and that is no verdict.
    blocking = [f for f in clean if f["severity"] == "important"]
    notes = [f for f in clean if f["severity"] != "important"]
    if verdict == "pass" and blocking:
        return None, "a pass verdict cannot carry an important finding"
    return {
        "verdict": "findings" if blocking else "pass",
        "stated_verdict": verdict,
        "findings": blocking,
        "notes": notes,
        "not_established": unverified,
    }, None


def build_review_prompt(
    plan: Plan,
    key: str,
    manifest: dict[str, Any],
    review_id: str,
    open_findings: list[dict],
    resolved_findings: list[dict],
    round_no: int = 1,
    round_cap: int = REVIEW_ROUND_CAP,
    changed: list[str] | None = None,
) -> str:
    def shown(fp: dict[str, Any] | None) -> str:
        if not fp:
            return "none delivered"
        where = fp.get("path") or fp.get("ref")
        if fp.get("sha256"):
            return f"{where} ({fp['type']}, sha256 {fp['sha256'][:12]})"
        if fp.get("type") == "missing":
            return f"{where} (absent: the path does not exist)"
        return f"{where} ({fp['type']}; NOT COVERED by this review: {fp.get('unpinned')})"

    gate = manifest["gate"]
    out = [
        f"# Gate review `{review_id}`",
        "",
        f"Gate `{key}` of plan `{plan.path}`: {gate['title']}",
        f"Gate criterion: {str(gate['done_when']).strip()}",
    ]
    if gate.get("brief"):
        out.append(f"Gate context: {str(gate['brief']).strip()}")
    out += [
        "",
        "The engine derived every input below from the plan and its delivery log. Review these.",
        "",
        "## Work under review",
    ]
    for n in manifest["work"]:
        delivery = n["delivery"] or {}
        out += [
            f"### `{n['node']}` ({n['kind']}): {n['title']}",
            f"- Done when: {str(n['done_when']).strip()}",
        ]
        if n.get("brief"):
            out.append(f"- Context: {str(n['brief']).strip()}")
        if n["implements"] or n["contracts"]:
            out.append(
                f"- Implements: {', '.join(n['implements']) or 'none'}; "
                f"contracts: {', '.join(n['contracts']) or 'none'}"
            )
        if n.get("verify"):
            out.append(
                f"- Engine check at delivery: `{n['verify']}` "
                f"(verify_ok={delivery.get('verify_ok')}; you cannot rerun it)"
            )
        out.append(f"- Deliverable: {shown(n['link'])}")
        out += [f"- Declared file: {shown(f)}" for f in n["declared_files"]]
        if n.get("handoff"):
            out.append(
                f"- Builder's handoff: {shown(n['handoff'])}. It is the builder's own account: "
                "check what it claims against the files, and treat what it lists under Open as "
                "leads. It is not evidence by itself."
            )
    if manifest["documents"]:
        out += ["", "## Reference documents"]
        out += [f"- {name}: {shown(fp)}" for name, fp in manifest["documents"].items()]
    if manifest["boundaries"]:
        out += ["", "## Already gated or external (context, not under review)"]
        for b in manifest["boundaries"]:
            label = b.get("node") or b.get("ref")
            detail = shown(b["link"]) if b.get("link") else f"done={b.get('done')}"
            out.append(f"- `{label}`: {detail}")
    if open_findings or resolved_findings:
        out += ["", "## Earlier findings on this gate"]
        out += [
            f"- `{f['ref']}` on {f.get('node') or 'the block'}: {f['summary']} "
            f"(criterion: {f['criterion']}; evidence: {f['evidence']}). Open: the work changed "
            "since. Check whether the defect is actually repaired, or whether the delivered work "
            "now carries evidence that the finding was wrong. An argument without evidence leaves "
            "it a finding."
            for f in open_findings
        ]
        out += [
            f"- `{f['ref']}` on {f.get('node') or 'the block'}: {f['summary']} Resolved by "
            f"{f.get('by')} as {f.get('resolution')}: {f.get('reason')} (evidence: "
            f"{f.get('evidence')}). Raise it again only on new evidence."
            for f in resolved_findings
        ]
    out += ["", f"## Round {round_no} of {round_cap}"]
    if round_no <= 1:
        out.append("This is the first review of this work. Review the whole block.")
    else:
        out.append(
            "Earlier rounds reviewed the whole block. In this round, decide whether each earlier "
            "finding is repaired, and review what changed since the last review. Raise a finding "
            "in a file that did not change only when it is important; otherwise record it as "
            "pre-existing."
        )
        if changed is None:
            out.append("The engine has no record of which files the last review saw, so judge for yourself what is new.")
        elif changed:
            out.append("Files that changed since the last review:")
            out += [f"- {path}" for path in changed[:80]]
            if len(changed) > 80:
                out.append(f"- and {len(changed) - 80} more")
        else:
            out.append("No reviewed file changed since the last review; only a handoff or a criterion did.")
    if round_no >= round_cap:
        out.append(
            f"This is the last round before the gate goes to {plan.owner}. If the same kind of "
            "defect keeps appearing round after round, say so in one finding about the approach, "
            "with node null, instead of reporting one more instance."
        )
    out += [
        "",
        "## What to decide",
        "For every node under review, decide from the files themselves whether its deliverable and "
        "declared files meet its \"Done when\" and what it implements, and whether the nodes fit "
        "together where one relies on another. An earlier finding that is still present is a "
        "finding again; do not repeat one that is repaired. If a criterion that later work depends "
        "on cannot be established with read-only tools, report it as a finding whose evidence "
        "starts with \"not established:\". An input marked NOT COVERED has no content identity and "
        "you may be unable to open it: rest no conclusion on it, and treat a criterion that "
        "depends on it as not established.",
        "",
        "Report a defect as its class. When what you found is one instance of a kind of mistake "
        "(the same omission in several views, the same placeholder in several records), search "
        "for the other instances and name them all in one finding, so that one repair covers them.",
        "",
        "Give every finding a severity:",
        "- `important`: a stated criterion is not met, or the work would fail or mislead in use. "
        "Only these keep the gate open.",
        "- `nit`: true, and it does not change whether a criterion is met: wording, naming, style, "
        "a further test for behaviour that is already shown to work.",
        "- `pre-existing`: a real defect in work this block did not change. It is recorded for "
        "the plan and is not held against this block.",
        "",
        "## Verdict",
        "End your reply with one fenced json block of this shape, and nothing after it:",
        "",
        "```json",
        json.dumps(
            {
                "review": review_id,
                "verdict": "pass | findings",
                "findings": [
                    {
                        "id": "F1",
                        "node": "<a node id under review, or null for the block as a whole>",
                        "severity": "important | nit | pre-existing",
                        "criterion": "<the done_when, contract, REQ/GAP id or invariant violated>",
                        "evidence": "<file:line or the exact observation>",
                        "summary": "<the defect in one sentence, as its class when it has one>",
                    }
                ],
                "not_established": ["<a lesser claim you could not check>"],
            },
            indent=2,
        ),
        "```",
        "",
        "The gate passes when no finding is `important`. Nits and pre-existing defects go in "
        "`findings` with that severity: they are recorded and shown to the owner, and they do not "
        "hold the gate. `findings` requires at least one finding.",
    ]
    return "\n".join(out)


def file_index(manifest: dict[str, Any]) -> dict[str, str]:
    """Every file under review with its digest, so the next round can be told what changed.

    A declared folder is listed file by file. An input with no content identity is left out.
    """
    out: dict[str, str] = {}
    plan_root = Path(str(manifest.get("plan") or ".")).resolve().parent

    def add(fp: dict[str, Any] | None) -> None:
        path = Path(str((fp or {}).get("path") or ""))
        if not fp or not fp.get("sha256") or not path.exists():
            return
        if fp.get("type") == "file":
            out[str(path)] = str(fp["sha256"])
        elif fp.get("type") == "dir":
            count = 0
            for cur, dirs, files in os.walk(path):
                # The engine's own files in the plan folder change on every event.
                owned = ENGINE_FILES if Path(cur).resolve() == plan_root else set()
                dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS and d not in owned]
                for name in files:
                    item = Path(cur) / name
                    if name not in owned and item.is_file() and count < MAX_TREE_FILES:
                        out[str(item)] = sha256_file(item)
                        count += 1

    for node in manifest["work"]:
        add(node.get("link"))
        add(node.get("handoff"))
        for fp in node["declared_files"]:
            add(fp)
    return out


def changed_since(previous: dict[str, str] | None, current: dict[str, str]) -> list[str] | None:
    """Paths added, removed or altered since the previous round; None when it left no index."""
    if previous is None:
        return None
    paths = sorted(set(previous) | set(current))
    return [p for p in paths if previous.get(p) != current.get(p)]


def note_lines(notes: list[dict]) -> list[str]:
    """A review's nits and pre-existing defects, for whoever reads its result."""
    if not notes:
        return []
    return ["recorded, not holding the gate:"] + [
        f"- {n['severity']}, {n.get('node') or 'the block'}: {n['summary']}" for n in notes
    ]


def review_limit_message(plan: Plan, key: str) -> str:
    """What to say when a gate has used its review rounds and still has findings open."""
    used, allowed = plan.review_rounds(key)
    open_ = plan.findings(key)[0]
    listed = "\n".join(
        f"- {f['ref']} on {f.get('node') or 'the block'}: {f['summary']}" for f in open_
    )
    return (
        f"{key} has had {used} review round(s), its limit of {allowed}, and {len(open_)} finding(s) "
        f"are still open, so no review was launched:\n{listed}\n"
        "More rounds of repairing one finding at a time will not converge. Step back: decide "
        "whether the approach is wrong, whether the criterion asks for more than the work needs, "
        f"or whether what is left is acceptable. Then bring the gate to {plan.owner} with that "
        f"judgment. {plan.owner} decides: `resolve-finding {key} --finding <ref> --resolution ... "
        f"--link <evidence> --reason ...` closes a finding, and `allow-reviews {key} --rounds N "
        '--note "<words>"` allows more rounds. Both are the owner\'s commands.'
    )


def do_allow_reviews(plan: Plan, key: str, rounds: int | None, note: str | None) -> tuple[int, str]:
    """The owner allows a gate more review rounds than its limit (people only; not on MCP)."""
    if plan.nodes[key].get("kind") != "gate":
        return 1, f"{key} is not a gate; only gates are reviewed"
    if not isinstance(rounds, int) or rounds < 1:
        return 1, "allow-reviews needs --rounds N, a whole number of further rounds"
    if not (note or "").strip():
        return 1, f"allow-reviews needs --note: {plan.owner}'s words on why more rounds are worth it"
    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        log_event(
            plan.root,
            {
                "event": "review_extension",
                "node": key,
                "rounds": rounds,
                "by": fresh.owner,
                "note": (note or "").strip(),
            },
        )
        used, allowed = Plan(plan.path).review_rounds(key)
    return 0, f"{key} may now have {allowed} review round(s); {used} used. Allowed by {fresh.owner}"


def review_refusal(plan: Plan, key: str) -> tuple[str | None, dict[str, Any] | None]:
    """Why no review of this gate may start now; otherwise the manifest it would inspect."""
    claim = plan.claims().get(key)
    if claim:
        return (
            f"{key} is already under review (attempt {attempt_of(claim)} by {claim.get('agent')}); "
            "a dispatcher recovers a dead review with `release --attempt`",
            None,
        )
    refusal = plan.dispatch_refusal()
    if refusal:
        return refusal, None
    if plan.at_review_limit(key):
        return review_limit_message(plan, key), None
    if not plan.ready(key):
        return f"{key} is not ready ({plan.state(key)})", None
    manifest = plan.review_manifest(key)
    undone = [
        n["node"]
        for n in manifest["work"] + manifest["boundaries"]
        if n.get("node") and not plan.done(n["node"])
    ]
    if undone:
        return f"{key} cannot be reviewed while part of its block is reopened: {', '.join(undone)}", None
    blocking, _ = identity_gaps(manifest)
    if blocking:
        listed = "\n".join(f"- {item}" for item in blocking)
        return (
            f"{key} has inputs with no content identity, so no review was launched: a pass could "
            f"not say which bytes it refers to.\n{listed}\n"
            "Save what the reviewer should read as a local file or directory and list it under "
            "that node's `files` in plan.yaml; narrow a declared tree to the paths the node wrote.",
            None,
        )
    stuck = unrepaired_findings(plan, key, manifest)
    if stuck:
        listed = "\n".join(
            f"- {f['ref']} on {f.get('node') or 'the block'}: {f['summary']}" for f in stuck
        )
        return (
            f"{key} has findings whose reviewed work is unchanged, so no review was launched:\n"
            f"{listed}\n"
            f"Reopen each node that needs repair with `pushback <node> --by {key} --reason ...` "
            "(a finding on the block covers every node it reviewed) and redeliver it changed. A "
            "finding you can show to be wrong is answered the same way: redeliver the node with "
            f"the evidence added, and the next review decides. Otherwise {plan.owner} closes it "
            f"with `resolve-finding {key} --finding <ref> ...`. Asking again does not clear a "
            "finding.",
            None,
        )
    return None, manifest


def do_review_gate(
    plan: Plan, key: str, *, launcher: Any = None, **overrides: Any
) -> tuple[int, str]:
    """Complete a gate only as the side effect of a launched, read-only review.

    The engine derives the inputs, claims the gate for this run, launches the reviewer, and then,
    under the lock, requires a successful terminal result, a well-formed verdict, the same live
    claim and unchanged inputs. Every run leaves a receipt and a `review` event; only `pass`
    delivers the gate, and only `findings` counts against the work.
    """
    if plan.nodes[key].get("kind") != "gate":
        return 1, f"{key} is not a gate; review-gate reviews gate nodes"
    settings = {**REVIEW_DEFAULTS, **{k: v for k, v in overrides.items() if v is not None}}
    if set(settings) - set(REVIEW_DEFAULTS):
        return 1, f"unknown review setting(s): {', '.join(sorted(set(settings) - set(REVIEW_DEFAULTS)))}"
    council = _council()
    root = plan.root
    clear_plan_cache()
    problem, _ = review_refusal(Plan(plan.path), key)
    if problem:
        return 1, problem
    verify_ok, verify_ms, verify_err = run_verify(plan, key)
    if not verify_ok:
        return 1, f"{key}: the gate's own verify fails, so no review was launched\n{verify_err}".rstrip()

    if settings["harness"] not in council.REVIEW_HARNESSES:
        return 1, f"--harness must be one of {', '.join(council.REVIEW_HARNESSES)} for a review"
    if settings["harness"] == "codex" and str(settings["model"]).startswith("claude"):
        settings["model"] = "codex-default"
    agent = f"launched-review:{settings['harness']}:{settings['model']}"
    with locked(root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        problem, manifest = review_refusal(fresh, key)
        if problem or manifest is None:
            return 1, problem or f"{key} cannot be reviewed"
        open_before, resolved_before = fresh.findings(key)
        used_rounds, allowed_rounds = fresh.review_rounds(key)
        round_no = used_rounds + 1
        files_now = file_index(manifest)
        changed_files = changed_since(fresh.previous_file_index(key), files_now) if used_rounds else []
        # The token is discarded: this process alone holds the review's claim, by its hash.
        _, attempt, digest = new_attempt()
        started = datetime.now(timezone.utc)
        review_id = f"review-{key}-{started.strftime('%Y%m%dT%H%M%SZ')}-{attempt[:6]}"
        log_event(
            root,
            {
                "event": "claim",
                "node": key,
                "agent": agent,
                "attempt": attempt,
                "token_sha256": digest,
                "review": review_id,
            },
        )

    inputs_digest = canonical_digest(manifest)
    _, uncovered = identity_gaps(manifest)
    reviewable = [n["node"] for n in manifest["work"]]
    prompt = build_review_prompt(
        fresh,
        key,
        manifest,
        review_id,
        open_before,
        resolved_before,
        round_no=round_no,
        round_cap=allowed_rounds,
        changed=changed_files,
    )
    pinned = [n["link"] for n in manifest["work"] if n["link"]]
    pinned += [f for n in manifest["work"] for f in n["declared_files"]]
    add_dirs = sorted(
        {str(root)}
        | {
            fp["path"] if fp["type"] == "dir" else str(Path(fp["path"]).parent)
            for fp in pinned
            if fp.get("path") and fp["type"] in {"file", "dir"}
        }
    )
    interrupted: BaseException | None = None
    try:
        run = (launcher or default_review_launcher)(
            prompt=prompt,
            system_prompt=review_system_prompt(settings["harness"]),
            model=settings["model"],
            effort=settings["effort"],
            max_turns=settings["max_turns"],
            max_budget_usd=settings["max_budget_usd"],
            timeout_s=settings["timeout_s"],
            cwd=str(git_toplevel(root) or root),
            add_dirs=add_dirs,
            harness=settings["harness"],
        )
    except BaseException as exc:  # a failed launch is an incomplete review, never a pass
        run = {"text": "", "meta": {}, "caught_error": f"launcher raised {type(exc).__name__}: {exc}"}
        if not isinstance(exc, Exception):
            interrupted = exc
    failure = council.terminal_failure(run)
    if not isinstance(run, dict):
        run = {"text": "", "meta": {}}
    meta = run.get("meta") if isinstance(run.get("meta"), dict) else {}
    text = str(run.get("text") or "")
    verdict, malformed = (None, None) if failure else parse_verdict(text, review_id, reviewable)

    receipts = root / ".receipts"
    receipt_path = receipts / f"{review_id}.json"
    with locked(root):
        clear_plan_cache()
        current = Plan(plan.path)
        live = current.claims().get(key)
        claim_live = bool(live) and live.get("token_sha256") == digest
        changed = changed_inputs(manifest, current.review_manifest(key))
        if failure:
            outcome, reason = "incomplete", failure
        elif malformed or verdict is None:
            outcome, reason = "incomplete", f"malformed verdict: {malformed}"
        elif not claim_live:
            outcome, reason = "stale", "the review's claim on the gate was released or replaced while it ran"
        elif changed:
            outcome, reason = "stale", f"reviewed inputs changed while the review ran: {', '.join(changed)}"
        elif current.seal_problems():
            outcome, reason = (
                "stale",
                "the plan stopped matching its seal while the review ran: "
                + "; ".join(current.seal_problems()),
            )
        else:
            outcome, reason = verdict["verdict"], ""
        per, block = work_digests(manifest)
        findings = verdict["findings"] if verdict and outcome == "findings" else []
        # Nits and pre-existing defects: recorded and shown to the owner, never holding the gate.
        notes = verdict["notes"] if verdict and outcome in {"pass", "findings"} else []
        closes = [f["ref"] for f in open_before] if outcome == "pass" else []
        cost = meta.get("total_cost_usd")
        usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
        used = sum(
            v
            for name in (
                "input_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
                "output_tokens",
            )
            if isinstance((v := usage.get(name)), int)
        )
        cost_basis = meta.get("cost_basis") or (
            "sdk-list-price" if isinstance(cost, (int, float)) else "not-stated"
        )
        # The model that actually ran, when the launcher could tell. Codex chooses its own
        # model, so the name asked for is only a placeholder there.
        requested_model = settings["model"]
        used_model = meta.get("model") if isinstance(meta.get("model"), str) and meta.get("model") else requested_model
        receipts.mkdir(exist_ok=True)
        (receipts / f"{review_id}.md").write_text(text + "\n", encoding="utf-8")
        receipt = {
            "schema": "work-dag.review-receipt.v1",
            "review": review_id,
            "gate": key,
            "plan": str(plan.path),
            "attempt": attempt,
            "outcome": outcome,
            "reason": reason,
            "claim_live_at_completion": claim_live,
            "inputs_changed_during_review": changed,
            "uncovered_inputs": uncovered,
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "repo_rev": git_head_rev(root),
            "launcher": {
                **settings,
                "model": used_model,
                "requested_model": requested_model,
                "tools": run.get("tools"),
                "credential_ref": run.get("credential_ref"),
            },
            "terminal": {
                **{
                    name: meta.get(name)
                    for name in (
                        "model",
                        "cost_basis",
                        "subtype",
                        "is_error",
                        "stop_reason",
                        "terminal_reason",
                        "session_id",
                        "num_turns",
                        "duration_ms",
                        "total_cost_usd",
                        "usage",
                        "model_usage",
                        "errors",
                    )
                },
                "caught_error": run.get("caught_error"),
                "timed_out": bool(run.get("timed_out")),
                "wall_ms": run.get("wall_ms"),
                "failure": failure,
            },
            "inputs_digest": inputs_digest,
            "inputs": manifest,
            "work": per,
            "block_work": block,
            "verdict": verdict,
            "malformed_verdict": malformed,
            "round": round_no,
            "round_cap": allowed_rounds,
            "changed_since_last_review": changed_files,
            "file_index": files_now,
            "notes": notes,
            "closes": closes,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "prompt": prompt,
            "output_markdown": str(receipts / f"{review_id}.md"),
        }
        receipt_path.write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8"
        )
        log_event(
            root,
            {
                "event": "review",
                "node": key,
                "review": review_id,
                "attempt": attempt,
                "outcome": outcome,
                "reason": reason,
                "inputs_digest": inputs_digest,
                "work": per,
                "block_work": block,
                "findings": findings,
                "notes": notes,
                "round": round_no,
                "round_cap": allowed_rounds,
                "closes": closes,
                "uncovered": uncovered,
                "receipt": str(receipt_path),
                "receipt_sha256": sha256_file(receipt_path),
                "model": used_model,
                "requested_model": requested_model,
                "harness": settings["harness"],
                "effort": settings["effort"],
                "session_id": meta.get("session_id"),
                "cost_usd": cost if isinstance(cost, (int, float)) else None,
                "cost_basis": cost_basis,
                "usage": {
                    name: usage[name]
                    for name in (
                        "input_tokens",
                        "cache_creation_input_tokens",
                        "cache_read_input_tokens",
                        "output_tokens",
                    )
                    if isinstance(usage.get(name), int)
                },
                "num_turns": meta.get("num_turns"),
                "wall_ms": run.get("wall_ms"),
            },
            refresh_dashboard=False,
        )
        # Only the attempt that still holds the gate may end its claim.
        if claim_live and outcome == "pass":
            ev: dict[str, Any] = {
                "event": "deliver",
                "node": key,
                "link": str(receipt_path),
                "note": f"launched review {review_id}: pass",
                "agent": agent,
                "attempt": attempt,
                "review": review_id,
                "repo_rev": git_head_rev(root),
                "verify_ok": True,
                "verify_ms": verify_ms,
                "model": used_model,
                "harness": settings["harness"],
                "effort": settings["effort"],
            }
            if used:
                ev["tokens"] = used
            if isinstance(cost, (int, float)):
                ev["cost_usd"] = float(cost)
                ev["cost_basis"] = cost_basis
            log_event(root, ev, refresh_dashboard=False)
        elif claim_live:
            log_event(
                root,
                {
                    "event": "release",
                    "node": key,
                    "note": f"review {review_id}: {outcome}",
                    "attempt": attempt,
                    "via": "review",
                },
                refresh_dashboard=False,
            )
        write_static_dashboard(plan.path)
    if interrupted is not None:
        raise interrupted

    tail = f"Receipt: {receipt_path}"
    if outcome == "pass":
        done = Plan(plan.path)
        lines = [f"{key}: review {review_id} passed; the gate is delivered with its receipt"]
        if closes:
            lines.append(f"closed by changed work and this pass: {', '.join(closes)}")
        if uncovered:
            lines.append(
                "not covered by this pass (no content identity): " + "; ".join(uncovered)
            )
        if verdict and verdict["not_established"]:
            lines.append(f"not established by the reviewer: {'; '.join(verdict['not_established'])}")
        lines += note_lines(notes)
        if done.is_sink(key):
            lines.append(f"waiting for {done.owner}'s acceptance")
        lines += [f"now ready: {describe(done, s)}" for s in done.successors()[key] if done.ready(s)]
        return 0, "\n".join(lines + [tail])
    if outcome == "findings":
        lines = [
            f"{key}: review {review_id} (round {round_no} of {allowed_rounds}) reported "
            f"{len(findings)} important finding(s); the gate stays open"
        ]
        lines += [
            f"- {review_id}#{f['id']} on {f['node'] or 'the block'}: {f['summary']} "
            f"(criterion: {f['criterion']}; evidence: {f['evidence']})"
            for f in findings
        ]
        lines += note_lines(notes)
        lines.append(
            "A reviewer's finding stays open until its work changes and a later review does not "
            f"raise it again. One from {plan.owner}'s send-back, or from work reopened downstream, "
            f"stays open until a review passes. {plan.owner} can resolve any finding on evidence."
        )
        if round_no >= allowed_rounds:
            lines.append(
                f"That was the last of {allowed_rounds} round(s). Repair these, then stop: the "
                f"gate goes to {plan.owner}, who closes findings with `resolve-finding` or allows "
                f"more rounds with `allow-reviews {key} --rounds N --note \"...\"`. If the same "
                "kind of defect keeps coming back, say so and propose a different approach."
            )
        else:
            lines.append(f"{allowed_rounds - round_no} round(s) remain before the gate goes to {plan.owner}.")
        return 1, "\n".join(lines + [tail])
    if outcome == "stale":
        return 1, (
            f"{key}: review {review_id} is stale ({reason}); its verdict does not certify the "
            f"current work and the gate stays open\n{tail}"
        )
    return 1, (
        f"{key}: review {review_id} is incomplete ({reason}); it neither passes nor counts "
        f"against the work\n{tail}"
    )


def do_resolve_finding(
    plan: Plan, key: str, finding: str, resolution: str, link: str | None, reason: str | None
) -> tuple[int, str]:
    """The owner closes a review finding on evidence (people only; not on MCP)."""
    if plan.nodes[key].get("kind") != "gate":
        return 1, f"{key} is not a gate; findings belong to gates"
    if resolution not in RESOLUTIONS:
        return 1, f"--resolution must be one of {', '.join(RESOLUTIONS)}"
    if not (reason or "").strip():
        return 1, "a resolution needs --reason: what the evidence shows"
    if not link or not link_resolves(link, plan.root):
        return 1, f"evidence {link!r} does not resolve; a finding closes on evidence, not argument"
    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        matches = [
            f
            for f in fresh.findings(key)[0]
            if f["ref"] == finding or f["ref"].endswith(f"#{finding}")
        ]
        if len(matches) != 1:
            return 1, f"{finding!r} matches {len(matches)} open finding(s) on {key}; nothing was resolved"
        ref = matches[0]["ref"]
        log_event(
            plan.root,
            {
                "event": "finding_resolved",
                "node": key,
                "finding": ref,
                "resolution": resolution,
                "evidence": link,
                "evidence_identity": fingerprint(link, plan.root),
                "reason": (reason or "").strip(),
                "by": fresh.owner,
            },
        )
    return 0, f"{ref} resolved as {resolution} by {fresh.owner}"


def do_add(path: Path, key: str, fields: dict) -> tuple[int, str]:
    root = path.resolve().parent
    with locked(root):
        clear_plan_cache()
        plan = Plan(path)
        if key in plan.nodes:
            return 1, f"node {key!r} already exists"
        node: dict[str, Any] = {
            "title": fields.get("title"),
            "kind": fields.get("kind") or "task",
            "done_when": fields.get("done_when"),
            "after": list(fields.get("after") or []),
        }
        for optional in ("verify", "owner", "brief", "subplan"):
            if fields.get(optional):
                node[optional] = fields[optional]
        for list_field in ("files", "implements", "contracts"):
            if fields.get(list_field):
                node[list_field] = list(fields[list_field])
        plan.data.setdefault("nodes", {})[key] = node
        plan.nodes = plan.data["nodes"]
        for node_obj in plan.nodes.values():
            node_obj.setdefault("after", [])
            node_obj.setdefault("files", [])
            node_obj.setdefault("implements", [])
            node_obj.setdefault("contracts", [])
        for later in fields.get("before") or []:
            if later in plan.nodes:
                plan.nodes[later].setdefault("after", []).append(key)
        hard = plan.structural()
        if hard:
            return 1, "\n".join(f"HARD {h}" for h in hard)
        broken = plan.seal_problems()
        if broken:
            return 1, (
                f"adding {key} here would change what {plan.owner} sealed ({'; '.join(broken)}). "
                "Add discovered work before the outcome it serves, or bring a changed outcome to "
                f"{plan.owner}. Nothing was added"
            )
        save_plan(plan)
    return 0, f"added {describe(plan, key)}"


def do_seal(plan: Plan, note: str | None = None) -> tuple[int, str]:
    """The owner confirms what this plan promises (people only; not on MCP)."""
    hard = plan.structural()
    if hard:
        return 1, "the graph has hard failures; fix them before sealing\n" + "\n".join(hard)
    with locked(plan.root):
        clear_plan_cache()
        fresh = Plan(plan.path)
        promised = fresh.promises()
        if not promised["outcomes"]:
            return 1, "this plan has no outcome to seal"
        log_event(
            plan.root,
            {
                "event": "seal",
                "by": fresh.owner,
                "note": (note or "").strip(),
                "promises": promised,
                "digest": canonical_digest(promised),
            },
        )
    lines = [f"sealed by {fresh.owner}: {canonical_digest(promised)[:12]}"]
    lines += [f"  document {name}" for name in promised["documents"]]
    lines += [f"  outcome {key}: {o['done_when']}" for key, o in promised["outcomes"].items()]
    lines.append(f"  {len(promised['requirements'])} requirement(s)")
    lines.append(
        "The task plan may still change. These outcomes, their criteria, the documents and the "
        f"requirements may not, until {fresh.owner} seals again."
    )
    return 0, "\n".join(lines)


VERBS_WITH_ID = {
    "brief",
    "claim",
    "deliver",
    "pushback",
    "release",
    "accept",
    "send-back",
    "add",
    "review-gate",
    "resolve-finding",
    "allow-reviews",
}
ALL_VERBS = [
    "check",
    "ready",
    "show",
    "status",
    "brief",
    "claim",
    "deliver",
    "pushback",
    "release",
    "review",
    "seal",
    "accept",
    "send-back",
    "review-gate",
    "resolve-finding",
    "allow-reviews",
    "add",
    "export-artifact",
    "sync-portal",
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("plan", type=Path)
    parser.add_argument("verb", choices=ALL_VERBS)
    parser.add_argument("id", nargs="?")
    parser.add_argument("--agent", default="unknown")
    parser.add_argument("--link")
    parser.add_argument("--note")
    parser.add_argument("--token", help="the claim token printed by claim")
    parser.add_argument(
        "--attempt",
        help="live attempt id (recovery release), or the delivery attempt shown (accept, send-back)",
    )
    parser.add_argument("--finding")
    parser.add_argument("--rounds", type=int, help="further review rounds the owner allows (allow-reviews)")
    parser.add_argument("--resolution", choices=RESOLUTIONS)
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    parser.add_argument(
        "--handoff",
        help="the worker's handoff file (deliver); default handoffs/<node>.<attempt>.md",
    )
    parser.add_argument(
        "--session",
        help="the worker session's transcript, receipt or id (deliver); usage is measured from it",
    )
    parser.add_argument(
        "--harness",
        help="what ran the work or the review: claude-code, codex, agy, agent-sdk",
    )
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--max-budget-usd", type=float)
    parser.add_argument("--timeout", type=float, help="review wall-clock limit in seconds")
    parser.add_argument("--model")
    parser.add_argument("--tokens", type=int)
    parser.add_argument("--cost", type=float)
    parser.add_argument("--by")
    parser.add_argument("--reason")
    parser.add_argument("--title")
    parser.add_argument("--kind")
    parser.add_argument("--done-when")
    parser.add_argument("--verify")
    parser.add_argument("--owner")
    parser.add_argument("--brief")
    parser.add_argument("--subplan")
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--implements", nargs="*", default=[])
    parser.add_argument("--contracts", nargs="*", default=[])
    parser.add_argument("--after", nargs="*", default=[])
    parser.add_argument("--before", nargs="*", default=[])
    parser.add_argument("--slug")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--portal-dir", type=Path)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--actor", default="carbon")
    args = parser.parse_args()

    clear_plan_cache()
    if args.verb in VERBS_WITH_ID and not args.id:
        parser.error(f"{args.verb} needs a node id")
    if args.verb == "deliver" and not (args.link and args.token):
        parser.error("deliver needs --link and the claim's --token")
    if args.verb == "resolve-finding" and not (
        args.finding and args.resolution and args.link and args.reason
    ):
        parser.error("resolve-finding needs --finding, --resolution, --link (evidence) and --reason")
    if args.verb == "pushback" and not (args.by and args.reason):
        parser.error("pushback needs --by and --reason")
    if args.verb == "send-back" and not (args.attempt and args.reason):
        parser.error("send-back needs --attempt (the delivery shown; `review` lists it) and --reason")
    if args.verb == "add":
        code, text = do_add(
            args.plan,
            args.id,
            {
                "title": args.title,
                "kind": args.kind,
                "done_when": args.done_when,
                "verify": args.verify,
                "owner": args.owner,
                "brief": args.brief,
                "subplan": args.subplan,
                "files": args.files,
                "implements": args.implements,
                "contracts": args.contracts,
                "after": args.after,
                "before": args.before,
            },
        )
    else:
        plan = Plan(args.plan)
        if args.verb != "check":
            if plan.structural():
                print("the graph has hard failures; run check", file=sys.stderr)
                return 1
            if args.id and args.id not in plan.nodes:
                print(f"unknown node {args.id!r}", file=sys.stderr)
                return 2
        if args.verb in {"export-artifact", "sync-portal"}:
            import portal_export

            if args.verb == "export-artifact":
                code, text = portal_export.do_export_artifact(
                    plan, slug=args.slug, output=args.output
                )
            else:
                code, text = portal_export.do_sync_portal(
                    plan,
                    slug=args.slug,
                    output=args.output,
                    portal_dir=args.portal_dir,
                    validate_only=args.validate_only,
                    actor=args.actor,
                )
        else:
            code, text = {
                "check": lambda: do_check(plan),
                "ready": lambda: do_ready(plan),
                "show": lambda: do_show(plan),
                "status": lambda: do_status(plan),
                "brief": lambda: do_brief(plan, args.id),
                "claim": lambda: do_claim(plan, args.id, args.agent),
                "deliver": lambda: do_deliver(
                    plan,
                    args.id,
                    args.link,
                    args.note,
                    token=args.token,
                    agent=args.agent,
                    model=args.model,
                    tokens=args.tokens,
                    cost_usd=args.cost,
                    handoff=args.handoff,
                    session=args.session,
                    harness=args.harness,
                    effort=args.effort,
                ),
                "pushback": lambda: do_pushback(plan, args.id, args.by, args.reason, args.token),
                "release": lambda: do_release(
                    plan, args.id, args.note, token=args.token, attempt=args.attempt
                ),
                "review-gate": lambda: do_review_gate(
                    plan,
                    args.id,
                    model=args.model,
                    effort=args.effort,
                    max_turns=args.max_turns,
                    max_budget_usd=args.max_budget_usd,
                    timeout_s=args.timeout,
                    harness=args.harness,
                ),
                "resolve-finding": lambda: do_resolve_finding(
                    plan, args.id, args.finding, args.resolution, args.link, args.reason
                ),
                "review": lambda: do_review(plan),
                "allow-reviews": lambda: do_allow_reviews(plan, args.id, args.rounds, args.note),
                "seal": lambda: do_seal(plan, args.note),
                "accept": lambda: do_accept(plan, args.id, args.attempt, args.note, args.agent),
                "send-back": lambda: do_send_back(
                    plan, args.id, args.attempt, args.reason, args.link
                ),
            }[args.verb]()
    print(text, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
