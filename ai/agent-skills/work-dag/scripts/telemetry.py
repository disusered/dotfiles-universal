#!/usr/bin/env python3
"""Project a work-dag run into Langfuse, and read it back.

`runs.jsonl` stays the source of truth. This module derives traces and scores from it, the same
way the dashboard and the Portal view are derived, and sends them to the Langfuse project the
rest of Carlos's tooling already uses. It runs anywhere `dag.py` runs; Portal is not needed.

What is sent
  One trace per attempt at a node (a claim, until it is delivered or released):
    - a root `agent` observation `dag-node` for the attempt;
    - a `generation` observation for the worker or reviewer session, when its usage was measured;
    - an `evaluator` observation for the node's `verify` command, when it has one.
  Scores, each attached to the attempt it judges:
    dag_verify          BOOLEAN      the node's verify command passed at delivery
    dag_handoff         BOOLEAN      the delivery carried a handoff file
    dag_review_verdict  CATEGORICAL  pass | findings | incomplete | stale, for a gate review
    dag_review_findings NUMERIC      how many findings that review raised
    dag_reopened        BOOLEAN      a later node, review or the owner reopened this delivery
    dag_owner_verdict   CATEGORICAL  accepted | sent-back, the owner's verdict on an outcome

What is never sent
  Identifiers, states, timings, usage and cost only. No node title, criterion, brief, handoff
  text, finding text, owner's words, prompt or model output: plans describe client work, and the
  export policy in Polychrome decision 0103 keeps document bodies and payloads local.

Rules this follows
  - Langfuse does not replace a trace or observation that is sent twice; it stores a duplicate.
    Every span is therefore sent once, and `.telemetry/sent.jsonl` beside the plan records it.
    Only attempts that have ended are sent, so an attempt is never sent half-finished.
  - Unknown usage is sent as unknown, never as zero. A cost is sent only when the session's own
    record states one, with its basis: a subscription session priced at list rates is an
    estimate, not a charge.
  - An export that fails never fails the work. Errors are returned and kept in the outbox.

Credentials, first match wins: `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`; the same names
with `_FILE`; the systemd user credentials Brain Portal provisions under
`~/.config/brain-langfuse/credentials/`. `LANGFUSE_BASE_URL` defaults to the
self-hosted instance those credentials belong to.

Usage:
  telemetry.py export <plan.yaml> [--environment NAME] [--dry-run]
  telemetry.py readback <plan.yaml>
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

DEFAULT_BASE_URL = "https://langfuse.disusered.com"
DEFAULT_ENVIRONMENT = "work-dag"
CRED_DIR = Path.home() / ".config" / "brain-langfuse" / "credentials"
SERVICE = "work-dag"
GROUPING = "grouping:work-dag-v1"
READ_PAUSE_S = 2.2  # the general API allows 30 requests a minute on the smallest plan


# --- credentials and transport -------------------------------------------------


def _secret(name: str, cred: str) -> str | None:
    direct = os.environ.get(name, "").strip()
    if direct:
        return direct
    file = os.environ.get(f"{name}_FILE")
    try:
        if file:
            return Path(file).read_text(encoding="utf-8").strip() or None
    except OSError:
        pass
    path = CRED_DIR / f"{cred}.cred"
    if path.is_file():
        try:
            proc = subprocess.run(
                ["systemd-creds", "--user", "decrypt", f"--name={cred}", str(path), "-"],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.decode().strip() or None
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def credentials() -> tuple[str, str, str] | None:
    """(base URL, public key, secret key), or None when tracing is not configured here."""
    public = _secret("LANGFUSE_PUBLIC_KEY", "langfuse-public-key")
    secret = _secret("LANGFUSE_SECRET_KEY", "langfuse-secret-key")
    if not public or not secret:
        return None
    base = os.environ.get("LANGFUSE_BASE_URL", "").strip() or DEFAULT_BASE_URL
    return base.rstrip("/"), public, secret


def request(
    creds: tuple[str, str, str],
    method: str,
    path: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> tuple[int | None, Any]:
    """One authenticated call: (status, parsed body or error text). Never raises."""
    base, public, secret = creds
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base}/api/public{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
            "User-Agent": "work-dag-telemetry",
            **(headers or {}),
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 2:
                time.sleep(min(60.0, float(exc.headers.get("Retry-After") or 5)))
                continue
            return exc.code, exc.read().decode("utf-8", errors="replace")[:500]
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return None, f"{type(exc).__name__}: {exc}"
    return None, "rate limited"


# --- identity ---------------------------------------------------------------------


def _hex(*parts: str, length: int) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:length]


def trace_id(slug: str, node: str, attempt: str) -> str:
    return _hex(SERVICE, slug, node, attempt, length=32)


def span_id(trace: str, name: str) -> str:
    return _hex(trace, name, length=16)


def _nanos(stamp: str | None) -> int | None:
    try:
        if not stamp:
            return None
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return int(when.timestamp() * 1_000_000_000)
    except ValueError:
        return None


def _attr(key: str, value: Any) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    if isinstance(value, (list, tuple)):
        return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": str(v)} for v in value]}}}
    if isinstance(value, dict):
        return {"key": key, "value": {"stringValue": json.dumps(value, sort_keys=True)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def span(
    *,
    trace: str,
    name: str,
    kind: str,
    start: int,
    end: int,
    parent: str | None = None,
    trace_attrs: dict[str, Any],
    attrs: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    span_name: str | None = None,
) -> dict[str, Any]:
    """One OTLP span. Trace-level attributes are repeated on every span, as Langfuse requires."""
    pairs = {**trace_attrs, "langfuse.observation.type": kind, **(attrs or {})}
    pairs.update({f"langfuse.observation.metadata.{k}": v for k, v in (metadata or {}).items()})
    out: dict[str, Any] = {
        "traceId": trace,
        "spanId": span_id(trace, span_name or name),
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(max(start, end)),
        "attributes": [a for a in (_attr(k, v) for k, v in pairs.items()) if a],
    }
    if parent:
        out["parentSpanId"] = parent
    return out


def otlp(spans: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": SERVICE}}]},
                "scopeSpans": [{"scope": {"name": SERVICE}, "spans": spans}],
            }
        ]
    }


def usage_details(used: dict[str, Any]) -> dict[str, int] | None:
    """Langfuse usage keys, matching the ones the brain-agent collector already sends."""
    names = {
        "input": "input_tokens",
        "output": "output_tokens",
        "cache_read_input_tokens": "cache_read_input_tokens",
        "cache_creation_input_tokens": "cache_creation_input_tokens",
    }
    out = {k: used[v] for k, v in names.items() if isinstance(used.get(v), int)}
    if not out:
        return None
    out["total"] = sum(out.values())
    return out


# --- the projection: runs.jsonl -> traces and scores -----------------------------------


def project(plan: Any, environment: str = DEFAULT_ENVIRONMENT) -> dict[str, Any]:
    """Every ended attempt as spans, and every judgment as a score. Pure: nothing is sent."""
    slug = plan.root.name
    sealed = plan.seal()
    release = str(sealed.get("digest") or "")[:12] if sealed else None
    traces: dict[str, dict[str, Any]] = {}
    scores: list[dict[str, Any]] = []
    open_claim: dict[str, dict] = {}
    deliveries: dict[tuple[str, str], str] = {}  # (node, attempt) -> trace id
    rounds: dict[str, int] = {}

    def score(trace: str, name: str, value: Any, data_type: str, at: str, key: str) -> None:
        scores.append(
            {
                "id": _hex(trace, name, key, length=32),
                "traceId": trace,
                "name": name,
                "value": value,
                "dataType": data_type,
                "environment": environment,
                "timestamp": at,
            }
        )

    def close(node: str, claim: dict, end: dict, outcome: str, review: dict | None = None) -> None:
        kind = str(plan.nodes.get(node, {}).get("kind") or "task")
        attempt = str(claim.get("attempt") or "legacy")
        tid = trace_id(slug, node, attempt)
        start = _nanos(claim.get("at")) or _nanos(end.get("at")) or 0
        finish = _nanos(end.get("at")) or start
        source = review or end
        raw_session, raw_usage = source.get("session"), source.get("usage")
        session: dict[str, Any] = raw_session if isinstance(raw_session, dict) else {}
        used: dict[str, Any] = session or (raw_usage if isinstance(raw_usage, dict) else {})
        harness = source.get("harness") or session.get("harness")
        model = source.get("model") or session.get("model")
        effort = source.get("effort") or (session.get("effort") if isinstance(session.get("effort"), str) else None)
        cost = source.get("cost_usd") if isinstance(source.get("cost_usd"), (int, float)) else session.get("cost_usd")
        basis = source.get("cost_basis") or session.get("cost_basis") or ("dispatcher-reported" if cost is not None else None)
        details = usage_details(used)
        tags = [GROUPING, "workload:work-dag", "surface:work-dag", f"plan:{slug}", f"kind:{kind}", f"outcome:{outcome}"]
        tags += [f"{k}:{v}" for k, v in (("harness", harness), ("model", model), ("effort", effort)) if v]
        trace_attrs = {
            "langfuse.trace.name": f"work-dag · {kind}",
            "langfuse.session.id": f"dag:{slug}",
            "langfuse.environment": environment,
            "langfuse.release": release,
            "langfuse.trace.tags": [t[:200] for t in tags],
            "langfuse.trace.metadata.plan": slug,
            "langfuse.trace.metadata.node": node,
            "langfuse.trace.metadata.attempt": attempt,
        }
        meta = {
            "plan": slug,
            "node": node,
            "attempt": attempt,
            "kind": kind,
            "agent": claim.get("agent"),
            "outcome": outcome,
            "round": rounds.get(node),
            "repoRev": end.get("repo_rev"),
            "handoff": bool(end.get("handoff")) if end.get("event") == "deliver" else None,
            "review": (review or {}).get("review"),
            "usageSource": session.get("usage_source") or ("receipt" if details else "unknown"),
            "costBasis": basis or "not-stated",
            "costStatus": "calculated-estimate" if isinstance(cost, (int, float)) else "unknown",
            "billing": session.get("billing"),
            "sessionId": session.get("session_id") or source.get("session_id"),
        }
        root = span(
            trace=tid, name="dag-node", kind="agent", start=start, end=finish,
            trace_attrs=trace_attrs, metadata=meta,
            attrs={"langfuse.observation.level": "ERROR" if outcome in {"verify-failed", "review-incomplete"} else "DEFAULT",
                   "langfuse.observation.status_message": outcome},
        )
        spans = [root]
        if details or model:
            g_start = _nanos(session.get("started_at")) or start
            g_end = _nanos(session.get("ended_at")) or finish
            attrs: dict[str, Any] = {"langfuse.observation.model.name": model}
            if details:
                attrs["langfuse.observation.usage_details"] = details
            if isinstance(cost, (int, float)):
                attrs["langfuse.observation.cost_details"] = {"total": float(cost)}
            if effort:
                attrs["langfuse.observation.model.parameters"] = {"effort": effort}
            spans.append(
                span(
                    trace=tid, name="review-session" if review else "worker-session", kind="generation",
                    start=g_start, end=g_end, parent=root["spanId"], trace_attrs=trace_attrs, attrs=attrs,
                    metadata={k: meta[k] for k in ("usageSource", "costBasis", "costStatus", "billing", "sessionId")}
                    | {"harness": harness, "requests": used.get("requests") or source.get("num_turns"),
                       "reasoningTokens": used.get("reasoning_tokens")},
                )
            )
        if end.get("event") == "deliver" and plan.nodes.get(node, {}).get("verify") and not review:
            ms = int(end.get("verify_ms") or 0)
            spans.append(
                span(
                    trace=tid, name="verify", kind="evaluator", start=max(start, finish - ms * 1_000_000),
                    end=finish, parent=root["spanId"], trace_attrs=trace_attrs,
                    attrs={"langfuse.observation.level": "DEFAULT" if end.get("verify_ok") else "ERROR"},
                    metadata={"verifyMs": ms, "verifyOk": bool(end.get("verify_ok"))},
                )
            )
        traces[tid] = {"node": node, "attempt": attempt, "outcome": outcome, "spans": spans}

    for event in plan.events:
        kind, node, at = event.get("event"), event.get("node"), str(event.get("at") or "")
        if not node:
            continue
        if kind == "claim":
            open_claim[node] = event
        elif kind == "review":
            claim = open_claim.get(node)
            if claim:
                outcome = f"review-{event.get('outcome')}"
                close(node, claim, event, outcome, review=event)
                tid = trace_id(slug, node, str(claim.get("attempt") or "legacy"))
                score(tid, "dag_review_verdict", str(event.get("outcome")), "CATEGORICAL", at, str(event.get("review")))
                score(tid, "dag_review_findings", len(event.get("findings") or []), "NUMERIC", at, str(event.get("review")))
                if event.get("outcome") == "pass":
                    deliveries[(node, str(claim.get("attempt") or "legacy"))] = tid
                open_claim.pop(node, None)
        elif kind == "deliver":
            claim = open_claim.pop(node, None)
            attempt = str(event.get("attempt") or (claim or {}).get("attempt") or "legacy")
            if event.get("review"):
                continue  # a gate's delivery restates its review, which was sent above
            rounds[node] = rounds.get(node, 0) + 1
            claim = claim or {"at": event.get("at"), "attempt": attempt, "agent": event.get("agent")}
            close(node, claim, event, "delivered" if event.get("verify_ok") is not False else "verify-failed")
            tid = trace_id(slug, node, attempt)
            deliveries[(node, attempt)] = tid
            if plan.nodes.get(node, {}).get("verify"):
                score(tid, "dag_verify", 1 if event.get("verify_ok") else 0, "BOOLEAN", at, "deliver")
            if plan.nodes.get(node, {}).get("kind") in {"task", "question"}:
                score(tid, "dag_handoff", 1 if event.get("handoff") else 0, "BOOLEAN", at, "deliver")
        elif kind == "release":
            claim = open_claim.pop(node, None)
            if claim and event.get("via") != "review":
                close(node, claim, event, "released")
        elif kind == "pushback":
            attempt = event.get("delivery_attempt")
            tid = deliveries.get((node, str(attempt))) if attempt else None
            if tid and event.get("via") == "send-back":
                score(tid, "dag_owner_verdict", "sent-back", "CATEGORICAL", at, str(event.get("send_back")))
            if tid:
                score(tid, "dag_reopened", 1, "BOOLEAN", at, "reopened")
        elif kind == "accept":
            tid = deliveries.get((node, str(event.get("delivery_attempt"))))
            if tid:
                score(tid, "dag_owner_verdict", "accepted", "CATEGORICAL", at, "accept")
    return {"plan": slug, "environment": environment, "traces": traces, "scores": scores}


# --- sending, once -----------------------------------------------------------------------


def _ledger(root: Path) -> tuple[Path, set[str]]:
    path = root / ".telemetry" / "sent.jsonl"
    sent: set[str] = set()
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(raw)
                sent.add(f"{row['kind']}:{row['id']}")
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
    return path, sent


def _record(path: Path, kind: str, ids: list[str], environment: str) -> None:
    path.parent.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(path, "a", encoding="utf-8") as handle:
        for item in ids:
            handle.write(json.dumps({"kind": kind, "id": item, "at": now, "environment": environment}) + "\n")


def send_spans(creds: tuple[str, str, str], spans: list[dict[str, Any]]) -> tuple[bool, str]:
    status, body = request(
        creds, "POST", "/otel/v1/traces", otlp(spans), {"x-langfuse-ingestion-version": "4"}
    )
    return status == 200, f"{status}: {body}"[:300]


def send_scores(creds: tuple[str, str, str], scores: list[dict[str, Any]]) -> tuple[bool, str]:
    status, body = request(creds, "POST", "/scores", scores)
    ok = status in {200, 202}
    return ok, f"{status}: {body}"[:300]


def export(plan_path: Path, environment: str = DEFAULT_ENVIRONMENT, dry_run: bool = False) -> dict[str, Any]:
    """Send what has not been sent. Returns a summary; an export problem is data, not an error."""
    import dag

    dag.clear_plan_cache()
    plan = dag.Plan(Path(plan_path))
    projected = project(plan, environment)
    ledger, sent = _ledger(plan.root)
    new_traces = {t: v for t, v in projected["traces"].items() if f"trace:{t}" not in sent}
    new_scores = [s for s in projected["scores"] if f"score:{s['id']}" not in sent]
    summary: dict[str, Any] = {
        "plan": projected["plan"],
        "environment": environment,
        "traces_total": len(projected["traces"]),
        "scores_total": len(projected["scores"]),
        "traces_new": len(new_traces),
        "scores_new": len(new_scores),
        "sent_traces": 0,
        "sent_scores": 0,
        "errors": [],
        "dry_run": dry_run,
    }
    outbox = plan.root / ".telemetry"
    outbox.mkdir(exist_ok=True)
    (outbox / "last-export.json").write_text(
        json.dumps({"traces": new_traces, "scores": new_scores}, indent=1) + "\n", encoding="utf-8"
    )
    if dry_run or not (new_traces or new_scores):
        return summary
    creds = credentials()
    if creds is None:
        summary["errors"].append("Langfuse credentials are not available here; nothing was sent")
        return summary
    for tid, item in new_traces.items():
        ok, detail = send_spans(creds, item["spans"])
        if ok:
            _record(ledger, "trace", [tid], environment)
            summary["sent_traces"] += 1
        else:
            summary["errors"].append(f"trace {item['node']}.{item['attempt']}: {detail}")
    for start in range(0, len(new_scores), 50):
        batch = new_scores[start : start + 50]
        ok, detail = send_scores(creds, batch)
        if ok:
            _record(ledger, "score", [s["id"] for s in batch], environment)
            summary["sent_scores"] += len(batch)
        else:
            summary["errors"].append(f"scores: {detail}")
    return summary


def readback(plan_path: Path) -> dict[str, Any]:
    """Compare what the log says should be in Langfuse with what Langfuse returns."""
    import dag

    dag.clear_plan_cache()
    plan = dag.Plan(Path(plan_path))
    _, sent = _ledger(plan.root)
    environments = set()
    ledger_path = plan.root / ".telemetry" / "sent.jsonl"
    if ledger_path.is_file():
        for raw in ledger_path.read_text(encoding="utf-8").splitlines():
            try:
                environments.add(json.loads(raw).get("environment") or DEFAULT_ENVIRONMENT)
            except json.JSONDecodeError:
                continue
    environment = sorted(environments)[-1] if environments else DEFAULT_ENVIRONMENT
    projected = project(plan, environment)
    creds = credentials()
    report: dict[str, Any] = {"plan": projected["plan"], "traces": [], "missing": [], "errors": []}
    if creds is None:
        report["errors"].append("Langfuse credentials are not available here")
        return report
    for tid, item in projected["traces"].items():
        if f"trace:{tid}" not in sent:
            continue
        expected_scores = sorted(s["name"] for s in projected["scores"] if s["traceId"] == tid)
        status, body = request(creds, "GET", f"/v2/observations?traceId={tid}&fields=core,basic,usage&limit=100")
        time.sleep(READ_PAUSE_S)
        rows = body.get("data") if isinstance(body, dict) else None
        if rows is None:
            report["errors"].append(f"observations {item['node']}: {status}: {str(body)[:200]}")
            continue
        status, body = request(creds, "GET", f"/v3/scores?traceId={tid}&limit=100")
        time.sleep(READ_PAUSE_S)
        got_scores = sorted(r.get("name") for r in body.get("data", [])) if isinstance(body, dict) else []
        entry = {
            "trace": tid,
            "node": item["node"],
            "attempt": item["attempt"],
            "outcome": item["outcome"],
            "observations_expected": len(item["spans"]),
            "observations_found": len(rows),
            "types_found": sorted({str(r.get("type")) for r in rows}),
            "scores_expected": expected_scores,
            "scores_found": got_scores,
        }
        report["traces"].append(entry)
        if entry["observations_found"] != entry["observations_expected"] or got_scores != expected_scores:
            report["missing"].append(f"{item['node']}.{item['attempt']}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("verb", choices=["export", "readback"])
    parser.add_argument("plan", type=Path)
    parser.add_argument("--environment", default=os.environ.get("WORK_DAG_ENVIRONMENT") or DEFAULT_ENVIRONMENT)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.verb == "export":
        result = export(args.plan, args.environment, args.dry_run)
    else:
        result = readback(args.plan)
    print(json.dumps(result, indent=2))
    return 1 if result.get("errors") or result.get("missing") else 0


if __name__ == "__main__":
    raise SystemExit(main())
