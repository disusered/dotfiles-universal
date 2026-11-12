#!/usr/bin/env python3
"""Evaluate a work-dag AI step against fixed cases, and compare runs.

The first step evaluated is the gate reviewer: the judge that decides whether a block of work
passes. A reviewer that passes broken work, or that invents defects in sound work, makes every
gate worthless, so it is measured before its verdicts are trusted and before its settings are
changed to save cost.

A case is a frozen review: the inputs a real review was given, the exact bytes it inspected,
and what a correct verdict is. `run` reviews every case under one configuration (harness,
model, effort) with the engine's current reviewer prompt, scores each result with deterministic
rules, and keeps the raw output. `compare` puts runs side by side.

Rescore the reviewer whenever its prompt, tools or model change: a run made before a change
describes the reviewer as it was. That rule, and the practice of turning every escaped defect
into a case, come from Anthropic's "How the Claude Code team does code review"
(https://claude.dev/blog/solving-code-review-at-anthropic/).

Scores (per case)
  eval_completed          BOOLEAN  the session ended and returned a well-formed verdict
  eval_verdict_correct    BOOLEAN  pass/findings matches the expected verdict
  eval_findings_recalled  NUMERIC  share of the known defects the reviewer raised (0..1)
  eval_unexpected         NUMERIC  findings raised that match no known defect

A known defect is matched by regular expressions over the finding's own text. That rule is
crude on purpose: it is reproducible and cheap, and its mistakes are visible in the retained
output. `eval_unexpected` is a count to read, not a penalty: an unexpected finding is either a
false alarm or a real defect the case's authors missed, and only a person can tell which.

Cases file (YAML)
  dataset: <name>
  description: <what is being judged>
  cases:
    - id: <slug>
      receipt: <path to a work-dag review receipt; its recorded inputs are what is reviewed>
      earlier_findings: <optional receipt whose findings were open when this review ran>
      round: <optional review round this case stands for; 2 when earlier_findings is given>
      prompt: recorded   # optional: replay the receipt's own prompt text, not the current one
      rewrite: [{from: <text in the prompt>, to: <replacement>}]   # point paths at the fixture
      fixtures: [{path: <dir or file>, sha256_prefix: <the engine's fingerprint, 12 hex>}]
      add_dirs: [<directories the reviewer may read>]
      cwd: <working directory>
      expect:
        verdict: pass | findings
        findings: [{id: <label>, any_of: [<regex>, ...]}]

Usage:
  evals.py run <cases.yaml> --label L [--harness H] [--model M] [--effort E] [--out DIR]
               [--max-budget-usd U] [--timeout S] [--case ID ...] [--no-langfuse]
  evals.py import <cases.yaml> --label L --case ID=<receipt.json> ... [--out DIR]
               score a review that already ran, from its receipt (a historical baseline)
  evals.py rescore <cases.yaml> [--out DIR]
               score every stored run again under the current cases file; launches nothing
  evals.py publish <cases.yaml> [--out DIR]
               rescore, and send every stored run's traces as well: once per Langfuse instance
  evals.py compare <out dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import council  # noqa: E402
import dag  # noqa: E402
import telemetry  # noqa: E402

EVAL_ENVIRONMENT = "work-dag-eval"


def load_cases(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    base = path.resolve().parent

    def resolved(value: str) -> str:
        p = Path(value).expanduser()
        return str(p if p.is_absolute() else (base / p).resolve())

    for case in doc["cases"]:
        case["receipt"] = resolved(case["receipt"])
        if case.get("earlier_findings"):
            case["earlier_findings"] = resolved(case["earlier_findings"])
        case["cwd"] = resolved(case.get("cwd") or ".")
        case["add_dirs"] = [resolved(d) for d in case.get("add_dirs") or []]
        for fixture in case.get("fixtures") or []:
            fixture["path"] = resolved(fixture["path"])
        for rule in case.get("rewrite") or []:
            rule["to"] = resolved(rule["to"]) if rule.get("to_path") else rule["to"]
    doc["_path"] = str(path.resolve())
    doc["_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return doc


def fixture_problems(case: dict[str, Any]) -> list[str]:
    """A case is only a fixed case while its bytes are the ones the original review inspected."""
    out = []
    for fixture in case.get("fixtures") or []:
        got = dag.fingerprint(fixture["path"], Path(case["cwd"])).get("sha256") or "missing"
        if not got.startswith(fixture["sha256_prefix"]):
            out.append(f"{fixture['path']} is {got[:12]}, expected {fixture['sha256_prefix']}")
    return out


def case_prompt(case: dict[str, Any], review_id: str) -> tuple[str, str, list[str]]:
    """(prompt, system prompt, reviewable node ids) for a review of the case's frozen inputs.

    By default the prompt is built now, by the engine's own prompt builder, from the inputs the
    original review's receipt recorded. That is what makes a rerun a rescoring of the reviewer
    as it is today: a changed prompt changes what is evaluated. `prompt: recorded` on a case
    replays the text the original review was sent instead, for comparing against the past.
    """
    receipt = json.loads(Path(case["receipt"]).read_text(encoding="utf-8"))

    def rewritten(text: str) -> str:
        for rule in case.get("rewrite") or []:
            text = text.replace(rule["from"], rule["to"])
        return text

    reviewable = [n["node"] for n in receipt["inputs"]["work"]]
    if case.get("prompt") == "recorded":
        return rewritten(receipt["prompt"].replace(receipt["review"], review_id)), dag.REVIEW_SYSTEM_PROMPT, reviewable
    manifest = json.loads(rewritten(json.dumps(receipt["inputs"])))
    open_findings: list[dict[str, Any]] = []
    if case.get("earlier_findings"):
        earlier = json.loads(Path(case["earlier_findings"]).read_text(encoding="utf-8"))
        open_findings = [
            {**f, "ref": f"{earlier['review']}#{f['id']}"} for f in (earlier.get("verdict") or {}).get("findings") or []
        ]
    round_no = int(case.get("round") or (2 if open_findings else 1))
    plan = SimpleNamespace(path=Path(str(manifest.get("plan"))), owner=str(case.get("owner") or "the owner"))
    prompt = dag.build_review_prompt(
        plan,  # type: ignore[arg-type]
        manifest["gate"]["node"],
        manifest,
        review_id,
        open_findings,
        [],
        round_no=round_no,
        round_cap=dag.REVIEW_ROUND_CAP,
        changed=[] if round_no <= 1 else None,
    )
    return prompt, dag.REVIEW_SYSTEM_PROMPT, reviewable


def score_verdict(case: dict[str, Any], verdict: dict[str, Any] | None, failure: str | None) -> dict[str, Any]:
    expect = case["expect"]
    known = expect.get("findings") or []
    raised = (verdict or {}).get("findings") or []
    texts = [" ".join(str(f.get(k) or "") for k in ("summary", "evidence", "criterion")) for f in raised]
    hit: dict[str, int | None] = {}
    claimed: set[int] = set()
    for defect in known:
        # One finding accounts for one known defect: a single broad finding cannot be counted
        # as having found two.
        index = next(
            (
                i
                for i, text in enumerate(texts)
                if i not in claimed and any(re.search(p, text, re.I | re.S) for p in defect["any_of"])
            ),
            None,
        )
        hit[defect["id"]] = index
        if index is not None:
            claimed.add(index)
    completed = verdict is not None
    return {
        "eval_completed": 1 if completed else 0,
        "eval_verdict_correct": 1 if completed and verdict["verdict"] == expect["verdict"] else 0,
        "eval_findings_recalled": (
            round(sum(1 for v in hit.values() if v is not None) / len(known), 3) if known and completed else None
        ),
        "eval_unexpected": len(raised) - len(claimed) if completed else None,
        "detail": {
            "expected_verdict": expect["verdict"],
            "verdict": (verdict or {}).get("verdict"),
            "failure": failure,
            "recalled": {k: (raised[v]["id"] if v is not None else None) for k, v in hit.items()},
            "unexpected": [raised[i]["id"] for i in range(len(raised)) if i not in claimed],
            "not_established": (verdict or {}).get("not_established") or [],
        },
    }


def measures(run: dict[str, Any]) -> dict[str, Any]:
    meta = run.get("meta") if isinstance(run.get("meta"), dict) else {}
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
    return {
        "wall_ms": run.get("wall_ms"),
        "num_turns": meta.get("num_turns"),
        "cost_usd": meta.get("total_cost_usd"),
        "cost_basis": meta.get("cost_basis") or ("sdk-list-price" if meta.get("total_cost_usd") is not None else "not-stated"),
        "input_tokens": usage.get("input_tokens"),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "session_id": meta.get("session_id"),
        "model": meta.get("model"),
    }


def ran_as(config: dict[str, Any], measured: dict[str, Any]) -> dict[str, Any]:
    """The configuration a case actually ran under. When the launcher read the model from the
    session's own record (Codex picks its own), that model replaces the name that was asked
    for, which is kept beside it: runs are compared and published by the model that ran."""
    model = measured.get("model")
    if not isinstance(model, str) or not model or model == config.get("model"):
        return config
    return {**config, "model": model, "requested_model": config.get("requested_model") or config.get("model")}


def run_case(case: dict[str, Any], config: dict[str, Any], out: Path) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    review_id = f"eval-{case['id']}-{started.strftime('%Y%m%dT%H%M%SZ')}"
    result: dict[str, Any] = {
        "case": case["id"],
        "review": review_id,
        "started_at": started.isoformat(timespec="seconds"),
        "config": config,
    }
    problems = fixture_problems(case)
    if problems:
        return {**result, "skipped": "; ".join(problems), "scores": score_verdict(case, None, "fixture changed")}
    prompt, _, reviewable = case_prompt(case, review_id)
    # The reviewer is told what it can actually do, which differs by harness.
    system_prompt = dag.review_system_prompt(config["harness"])
    run = council.launch_review(
        prompt=prompt,
        system_prompt=system_prompt,
        model=config["model"],
        effort=config["effort"],
        max_turns=config["max_turns"],
        max_budget_usd=config["max_budget_usd"],
        timeout_s=config["timeout_s"],
        cwd=case["cwd"],
        add_dirs=case["add_dirs"],
        harness=config["harness"],
    )
    failure = council.terminal_failure(run)
    text = str(run.get("text") or "")
    verdict, malformed = (None, None) if failure else dag.parse_verdict(text, review_id, reviewable)
    (out / f"{case['id']}.md").write_text(text + "\n", encoding="utf-8")
    measured = measures(run)
    result.update(
        {
            "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "verdict": verdict,
            "config": ran_as(config, measured),
            "measures": measured,
            "scores": score_verdict(case, verdict, failure or (f"malformed verdict: {malformed}" if malformed else None)),
        }
    )
    (out / f"{case['id']}.json").write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    return result


def import_case(case: dict[str, Any], receipt_path: Path, config: dict[str, Any], out: Path) -> dict[str, Any]:
    """Score a review that already ran. Its receipt is the record; nothing is launched."""
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    terminal = receipt.get("terminal") or {}
    launcher = receipt.get("launcher") or {}
    result = {
        "case": case["id"],
        "review": receipt.get("review"),
        "started_at": receipt.get("started_at"),
        "finished_at": receipt.get("finished_at"),
        "imported_from": str(receipt_path),
        "config": {**config, **{k: launcher[k] for k in ("model", "effort", "max_turns", "max_budget_usd") if k in launcher},
                   "harness": launcher.get("harness") or "agent-sdk"},
        "verdict": receipt.get("verdict"),
        "measures": measures({"meta": terminal, "wall_ms": terminal.get("wall_ms")}),
        "scores": score_verdict(case, receipt.get("verdict"), terminal.get("failure")),
    }
    (out / f"{case['id']}.json").write_text(json.dumps(result, indent=2, default=str) + "\n", encoding="utf-8")
    return result


def summarize(label: str, doc: dict[str, Any], config: dict[str, Any], results: list[dict[str, Any]], out: Path) -> dict[str, Any]:
    def total(name: str) -> float | None:
        values = [r.get("measures", {}).get(name) for r in results]
        return round(sum(values), 4) if values and all(isinstance(v, (int, float)) for v in values) else None

    recalled = [r["scores"]["eval_findings_recalled"] for r in results if r["scores"]["eval_findings_recalled"] is not None]
    # The run's configuration names the model its cases ran on, when they agree on one.
    ran = {json.dumps(r.get("config") or {}, sort_keys=True) for r in results if not r.get("skipped")}
    if len(ran) == 1:
        config = json.loads(next(iter(ran)))
    summary = {
        "label": label,
        "dataset": doc["dataset"],
        "cases_file": doc["_path"],
        "cases_sha256": doc["_sha256"],
        "config": config,
        "cases": len(results),
        "completed": sum(r["scores"]["eval_completed"] for r in results),
        "verdicts_correct": sum(r["scores"]["eval_verdict_correct"] for r in results),
        "findings_recalled": round(sum(recalled) / len(recalled), 3) if recalled else None,
        "unexpected_findings": sum(r["scores"]["eval_unexpected"] or 0 for r in results),
        "cost_usd": total("cost_usd"),
        "cost_basis": sorted({str(r.get("measures", {}).get("cost_basis")) for r in results}),
        "wall_ms": total("wall_ms"),
        "output_tokens": total("output_tokens"),
        "results": [{"case": r["case"], **{k: v for k, v in r["scores"].items() if k != "detail"},
                     "detail": r["scores"]["detail"], "measures": r.get("measures")} for r in results],
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    return summary


def to_langfuse(
    label: str, doc: dict[str, Any], results: list[dict[str, Any]], scores_only: bool = False
) -> dict[str, Any]:
    """One trace per case, tied to a Langfuse dataset item so runs can be compared there.

    Sent: case and run identifiers, configuration, timings, usage, cost and scores. Not sent:
    the prompt, the reviewed files, or the reviewer's text. Langfuse stores a trace sent twice
    as a duplicate but overwrites a score sent again under the same id, so a rescore sends
    `scores_only`.
    """
    creds = telemetry.credentials()
    report: dict[str, Any] = {"sent_traces": 0, "sent_scores": 0, "errors": []}
    if creds is None:
        report["errors"].append("Langfuse credentials are not available here; nothing was sent")
        return report
    status, dataset = telemetry.request(creds, "POST", "/v2/datasets", {"name": doc["dataset"], "description": doc.get("description")})
    dataset_id = dataset.get("id") if isinstance(dataset, dict) else None
    if not dataset_id:
        report["errors"].append(f"dataset: {status}: {str(dataset)[:200]}")
        return report
    experiment = telemetry._hex("eval", doc["dataset"], label, length=32)
    spans, scores = [], []
    for r in results:
        if r.get("skipped"):
            continue
        item_id = f"{doc['dataset']}:{r['case']}"
        expect = next(c for c in doc["cases"] if c["id"] == r["case"])["expect"]
        status, item = telemetry.request(
            creds, "POST", "/dataset-items",
            {"datasetName": doc["dataset"], "id": item_id, "input": {"case": r["case"]},
             "expectedOutput": {"verdict": expect["verdict"], "known_defects": [f["id"] for f in expect.get("findings") or []]}},
        )
        if not (isinstance(item, dict) and item.get("id")):
            report["errors"].append(f"dataset item {r['case']}: {status}: {str(item)[:200]}")
            continue
        tid = telemetry._hex("eval", doc["dataset"], label, r["case"], str(r.get("review")), length=32)
        m, cfg = r.get("measures") or {}, r["config"]
        start = telemetry._nanos(r.get("started_at")) or 0
        end = telemetry._nanos(r.get("finished_at")) or start
        root_id = telemetry.span_id(tid, "eval-case")
        common = {
            "langfuse.trace.name": f"work-dag-eval · {doc['dataset']}",
            "langfuse.session.id": f"eval:{doc['dataset']}:{label}",
            "langfuse.environment": EVAL_ENVIRONMENT,
            "langfuse.trace.tags": [telemetry.GROUPING, "workload:work-dag-eval", "surface:work-dag",
                                    f"dataset:{doc['dataset']}", f"run:{label}", f"harness:{cfg['harness']}",
                                    f"model:{cfg['model']}", f"effort:{cfg['effort']}"],
            "langfuse.experiment.id": experiment,
            "langfuse.experiment.name": label,
            "langfuse.experiment.dataset.id": dataset_id,
            "langfuse.experiment.item.id": item["id"],
            "langfuse.experiment.item.root_observation_id": root_id,
            "langfuse.experiment.metadata.cases_sha256": doc["_sha256"][:12],
        }
        detail = r["scores"]["detail"]
        spans.append(telemetry.span(
            trace=tid, name="eval-case", kind="evaluator", start=start, end=end, trace_attrs=common,
            attrs={"langfuse.observation.output": {"verdict": detail["verdict"], "recalled": detail["recalled"],
                                                   "unexpected": len(detail["unexpected"])},
                   "langfuse.experiment.item.expected_output": {"verdict": expect["verdict"]}},
            metadata={"case": r["case"], "review": r.get("review"), "imported": bool(r.get("imported_from")),
                      "failure": detail["failure"]},
        ))
        usage = telemetry.usage_details(m)
        attrs: dict[str, Any] = {"langfuse.observation.model.name": cfg["model"],
                                 "langfuse.observation.model.parameters": {"effort": cfg["effort"]}}
        if usage:
            attrs["langfuse.observation.usage_details"] = usage
        if isinstance(m.get("cost_usd"), (int, float)):
            attrs["langfuse.observation.cost_details"] = {"total": float(m["cost_usd"])}
        spans.append(telemetry.span(
            trace=tid, name="review-session", kind="generation", start=start, end=end, parent=root_id,
            trace_attrs=common, attrs=attrs,
            metadata={"harness": cfg["harness"], "costBasis": m.get("cost_basis"), "sessionId": m.get("session_id"),
                      "requests": m.get("num_turns"),
                      "usageSource": "receipt" if usage else "unknown",
                      "costStatus": "calculated-estimate" if isinstance(m.get("cost_usd"), (int, float)) else "unknown"},
        ))
        at = r.get("finished_at") or r.get("started_at")
        for name in ("eval_completed", "eval_verdict_correct", "eval_findings_recalled", "eval_unexpected"):
            value = r["scores"][name]
            if value is None:
                continue
            scores.append({
                "id": telemetry._hex(tid, name, length=32), "traceId": tid, "observationId": root_id, "name": name,
                "value": value, "dataType": "BOOLEAN" if name in {"eval_completed", "eval_verdict_correct"} else "NUMERIC",
                "environment": EVAL_ENVIRONMENT, "timestamp": at,
            })
    by_trace: dict[str, list[dict[str, Any]]] = {}
    for s in [] if scores_only else spans:
        by_trace.setdefault(s["traceId"], []).append(s)
    for group in by_trace.values():
        ok, detail = telemetry.send_spans(creds, group)
        if ok:
            report["sent_traces"] += 1
        else:
            report["errors"].append(f"trace: {detail}")
    if scores:
        ok, detail = telemetry.send_scores(creds, scores)
        if ok:
            report["sent_scores"] = len(scores)
        else:
            report["errors"].append(f"scores: {detail}")
    report["experiment"] = experiment
    report["dataset_id"] = dataset_id
    return report


def rescore(doc: dict[str, Any], out: Path, publish: bool = False) -> list[dict[str, Any]]:
    """Recompute every stored run's scores under the current cases file. No session is launched:
    the verdicts on disk are scored again, so all runs are judged by one rule.

    Scores are sent again, which overwrites them. With `publish`, the traces are sent too: use
    it once per Langfuse instance, since a trace sent twice to one instance is kept twice."""
    cases = {c["id"]: c for c in doc["cases"]}
    summaries = []
    for path in sorted(out.glob("*/summary.json")):
        old = json.loads(path.read_text(encoding="utf-8"))
        results = []
        for case_path in sorted(path.parent.glob("*.json")):
            if case_path.name == "summary.json":
                continue
            r = json.loads(case_path.read_text(encoding="utf-8"))
            if r.get("case") not in cases:
                continue
            failure = (r.get("scores") or {}).get("detail", {}).get("failure")
            r["scores"] = score_verdict(cases[r["case"]], r.get("verdict"), failure)
            r["config"] = ran_as(r.get("config") or old["config"], r.get("measures") or {})
            case_path.write_text(json.dumps(r, indent=2, default=str) + "\n", encoding="utf-8")
            results.append(r)
        summary = summarize(old["label"], doc, old["config"], results, path.parent)
        summary["rescored"] = True
        summary["langfuse"] = to_langfuse(old["label"], doc, results, scores_only=not publish)
        path.write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
        summaries.append(summary)
    return summaries


def compare(out: Path) -> str:
    rows = []
    for path in sorted(out.glob("*/summary.json")):
        s = json.loads(path.read_text(encoding="utf-8"))
        c = s["config"]
        rows.append((
            s["label"], c["harness"], c["model"], c["effort"], f"{s['completed']}/{s['cases']}",
            f"{s['verdicts_correct']}/{s['cases']}",
            "n/a" if s["findings_recalled"] is None else f"{s['findings_recalled']:.2f}",
            str(s["unexpected_findings"]),
            "unknown" if s["cost_usd"] is None else f"${s['cost_usd']:.2f}",
            "unknown" if s["wall_ms"] is None else f"{s['wall_ms'] / 60000:.1f} min",
            "unknown" if s["output_tokens"] is None else f"{int(s['output_tokens']):,}",
        ))
    head = ("Run", "Harness", "Model", "Effort", "Completed", "Verdict right", "Known defects found",
            "Other findings", "Cost, list price", "Wall time", "Output tokens")
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("verb", choices=["run", "import", "rescore", "publish", "compare"])
    parser.add_argument("target", type=Path, help="the cases file, or for compare the results directory")
    parser.add_argument("--label")
    parser.add_argument("--harness", default=dag.REVIEW_DEFAULTS["harness"], choices=council.REVIEW_HARNESSES)
    parser.add_argument("--model", default=dag.REVIEW_DEFAULTS["model"])
    parser.add_argument("--effort", default=dag.REVIEW_DEFAULTS["effort"])
    parser.add_argument("--max-turns", type=int, default=40)
    parser.add_argument("--max-budget-usd", type=float, default=8.0)
    parser.add_argument("--timeout", type=float, default=1500.0)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument(
        "--prompt",
        choices=["current", "recorded"],
        help="for run: build each case's prompt with the engine's current builder (default), or "
        "replay the text its original review was sent, to compare a prompt change against the past",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--no-langfuse", action="store_true")
    args = parser.parse_args()
    if args.verb == "compare":
        print(compare(args.target))
        return 0
    if args.verb in {"rescore", "publish"}:
        doc = load_cases(args.target)
        out = args.out or args.target.resolve().parent / "results"
        for summary in rescore(doc, out, publish=args.verb == "publish"):
            print(json.dumps({k: summary[k] for k in ("label", "completed", "verdicts_correct", "findings_recalled", "unexpected_findings")}))
        print(compare(out))
        return 0
    if not args.label:
        parser.error(f"{args.verb} needs --label, the name of this run")
    doc = load_cases(args.target)
    out = (args.out or args.target.resolve().parent / "results") / args.label
    out.mkdir(parents=True, exist_ok=True)
    config = {
        "harness": args.harness,
        "model": "codex-default" if args.harness == "codex" and args.model.startswith("claude") else args.model,
        "effort": args.effort, "max_turns": args.max_turns,
        "max_budget_usd": args.max_budget_usd, "timeout_s": args.timeout,
    }
    if args.verb == "import":
        given = dict(item.split("=", 1) for item in args.case)
        results = [import_case(c, Path(given[c["id"]]), config, out) for c in doc["cases"] if c["id"] in given]
        config = results[0]["config"] if results else config
    else:
        cases = [c for c in doc["cases"] if not args.case or c["id"] in args.case]
        if args.prompt:
            cases = [{**c, "prompt": args.prompt} for c in cases]
            config["prompt"] = args.prompt
        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(cases) or 1) as pool:
            results = list(pool.map(lambda c: run_case(c, config, out), cases))
        print(f"ran {len(results)} case(s) in {time.monotonic() - t0:.0f}s", file=sys.stderr)
    summary = summarize(args.label, doc, config, results, out)
    if not args.no_langfuse:
        summary["langfuse"] = to_langfuse(args.label, doc, results)
        (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
