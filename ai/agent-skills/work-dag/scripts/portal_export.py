#!/usr/bin/env python3
"""Export a Work DAG (plan.yaml + runs.jsonl) as a Brain Portal portal.artifact.v1 document.

Decoupled from dag.py so stigmergic graph mechanics stay minimal and local while Brain Portal
consumes declarative Generative UI blocks (`StatGrid`, `Tabs`, `DagGraph`, `DagFrontier`,
`DagNodeInspector`). When a plan contains `kind: subplan` nodes, `build_artifact_dict` expands
resolved child plans into a unified `compositeNodes` graph (with `crossPlanAfter` edges and
track groups) rendered as the primary graph tab alongside the subplan rollup and frontier views.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from dag import Plan

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
DEFAULT_PORTAL_DIR = Path("/home/carlos/Development/ME/herding-cats/projects/brain-portal")


def normalize_artifact_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    if not cleaned:
        cleaned = "work-dag"
    if not SLUG_RE.match(cleaned):
        raise ValueError(f"Invalid artifact slug after normalization: {cleaned!r}")
    return cleaned


def default_slug_for_plan(plan: "Plan") -> str:
    folder = plan.root.name
    base = normalize_artifact_slug(folder)
    return base if base.startswith("dag-") else f"dag-{base}"


def short_plan_slug(slug: str) -> str:
    stripped = DATE_PREFIX_RE.sub("", slug).strip("-")
    return stripped or slug


def track_label_for_plan(plan: "Plan", slug: str) -> str:
    if plan.title:
        head = plan.title.split("—")[0].split(":")[0].strip()
        if 0 < len(head) <= 28:
            return head
    return short_plan_slug(slug)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def _append_plan_sources(
    sources: list[dict[str, Any]],
    seen_uris: set[str],
    plan: "Plan",
    now_iso: str,
) -> None:
    candidates = [
        plan.path,
        plan.root / "runs.jsonl",
        plan.root / "spec.md",
        plan.root / "pairs.csv",
        plan.root / "contracts.yaml",
    ]
    for fpath in candidates:
        if fpath.is_file():
            uri = str(fpath.resolve())
            if uri in seen_uris:
                continue
            seen_uris.add(uri)
            sources.append(
                {
                    "kind": "file",
                    "uri": uri,
                    "label": f"{plan.root.name}/{fpath.name}",
                    "digest": sha256_file(fpath),
                    "retrievedAt": now_iso,
                }
            )


def _export_single_node(
    plan: "Plan",
    key: str,
    *,
    node_id: str,
    depth_val: int,
    sink: bool,
    after_ids: list[str],
    cross_plan_after_ids: list[str] | None = None,
    unresolved_remote: list[str] | None = None,
    group_obj: dict[str, Any] | None = None,
) -> dict[str, Any]:
    node = plan.nodes[key]
    state = plan.state(key)
    claims = plan.claims()
    person = node.get("kind") in {"input", "decision"} and bool(node.get("owner"))
    is_local_sink = plan.is_sink(key)
    # A gate that has used its review rounds with findings still open waits on the owner, as
    # the status file and the dashboard also say.
    at_review_limit = node.get("kind") == "gate" and plan.at_review_limit(key)
    your_turn = (
        (state == "ready" and person)
        or (is_local_sink and node.get("kind") != "subplan" and state == "review")
        or at_review_limit
    )
    delivery = plan.latest_delivery(key)
    receipt = plan.node_receipt(key)

    subplan_obj: dict[str, Any] | None = None
    if node.get("kind") == "subplan" and node.get("subplan"):
        sub_slug = str(node["subplan"])
        child, _ = plan.resolve_remote_plan(sub_slug)
        child_artifact_slug = normalize_artifact_slug(
            sub_slug if sub_slug.startswith("dag-") else f"dag-{sub_slug}"
        )
        if child is not None and not child.structural():
            subplan_obj = {
                "slug": sub_slug,
                "title": child.title or sub_slug,
                "artifactHref": f"/artifacts/{child_artifact_slug}",
                "totalNodes": len(child.nodes),
                "doneNodes": sum(1 for ck in child.nodes if child.done(ck)),
                "readyNodes": sum(1 for ck in child.nodes if child.ready(ck)),
            }
        else:
            subplan_obj = {
                "slug": sub_slug,
                "title": sub_slug,
                "artifactHref": None,
                "totalNodes": 0,
                "doneNodes": 0,
                "readyNodes": 0,
            }

    active_agent = claims.get(key, {}).get("agent") or receipt.get("agent")
    link_val = delivery.get("link") if (delivery and plan.delivered(key)) else None

    out: dict[str, Any] = {
        "id": node_id,
        "title": node["title"],
        "kind": node["kind"],
        "state": state,
        "depth": depth_val,
        "sink": sink,
        "yourTurn": your_turn,
        "owner": node.get("owner"),
        "agent": active_agent,
        "doneWhen": node["done_when"],
        "brief": node.get("brief"),
        "verify": node.get("verify"),
        "files": list(node.get("files") or []),
        "implements": list(node.get("implements") or []),
        "after": after_ids,
        "remoteAfter": unresolved_remote
        if unresolved_remote is not None
        else [r[0] for r in plan.remote_preds(key)],
        "link": link_val,
        "pushbacks": [
            {"by": p["by"], "reason": p["reason"]}
            for p in plan.pushbacks_since_delivery(key)
        ],
        "receipt": receipt,
        "subplan": subplan_obj,
    }
    if cross_plan_after_ids:
        out["crossPlanAfter"] = cross_plan_after_ids
    if group_obj is not None:
        out["group"] = group_obj
    return out


def _build_composite_federation(
    root_plan: "Plan",
    sources: list[dict[str, Any]],
    seen_source_uris: set[str],
    now_iso: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]] | None:
    """Expand resolved `kind: subplan` children into one unified composite DAG."""
    root_slug = root_plan.root.name
    plans_by_slug: dict[str, "Plan"] = {root_slug: root_plan}
    plan_order: list[str] = []

    def discover(curr_plan: "Plan") -> None:
        for key in curr_plan.topo():
            node = curr_plan.nodes[key]
            if node.get("kind") == "subplan" and node.get("subplan"):
                sub_slug = str(node["subplan"])
                if sub_slug in plans_by_slug:
                    continue
                child, err = curr_plan.resolve_remote_plan(sub_slug)
                if err or child is None or child.structural():
                    continue
                plans_by_slug[sub_slug] = child
                discover(child)
                plan_order.append(sub_slug)

    discover(root_plan)
    if not plan_order:
        return None

    plan_order.append(root_slug)
    for p_slug in plan_order:
        if p_slug != root_slug:
            _append_plan_sources(sources, seen_source_uris, plans_by_slug[p_slug], now_iso)

    # Assign track groups (hues 1..5 for child subplans, 6 for umbrella master)
    group_by_slug: dict[str, dict[str, Any]] = {}
    for idx, p_slug in enumerate(plan_order):
        p_obj = plans_by_slug[p_slug]
        if p_slug == root_slug:
            group_by_slug[p_slug] = {
                "slug": p_slug,
                "label": "Umbrella Master",
                "hue": 6,
                "artifactHref": None,
            }
        else:
            art_slug = normalize_artifact_slug(
                p_slug if p_slug.startswith("dag-") else f"dag-{p_slug}"
            )
            group_by_slug[p_slug] = {
                "slug": p_slug,
                "label": track_label_for_plan(p_obj, p_slug),
                "hue": (idx % 5) + 1,
                "artifactHref": f"/artifacts/{art_slug}",
            }

    # Count non-subplan node key collisions across participating plans
    key_counts: dict[str, int] = {}
    for p_slug in plan_order:
        p_obj = plans_by_slug[p_slug]
        for key, node in p_obj.nodes.items():
            if node.get("kind") == "subplan":
                continue
            key_counts[key] = key_counts.get(key, 0) + 1

    comp_id_map: dict[tuple[str, str], str] = {}
    meta_by_comp_id: dict[str, tuple[str, str]] = {}
    for p_slug in plan_order:
        p_obj = plans_by_slug[p_slug]
        prefix = short_plan_slug(p_slug)
        for key in p_obj.topo():
            if p_obj.nodes[key].get("kind") == "subplan":
                continue
            cid = key if key_counts.get(key, 0) == 1 else f"{prefix}--{key}"
            comp_id_map[(p_slug, key)] = cid
            meta_by_comp_id[cid] = (p_slug, key)

    def resolve_node_outputs(p_slug: str, key: str, visited: set[tuple[str, str]]) -> list[str]:
        if (p_slug, key) in visited or p_slug not in plans_by_slug:
            return []
        visited = visited | {(p_slug, key)}
        p_obj = plans_by_slug[p_slug]
        if key not in p_obj.nodes:
            return []
        node = p_obj.nodes[key]
        if node.get("kind") != "subplan":
            cid = comp_id_map.get((p_slug, key))
            return [cid] if cid else []
        sub_slug = str(node.get("subplan") or "")
        if sub_slug not in plans_by_slug:
            return []
        child = plans_by_slug[sub_slug]
        out_ids: list[str] = []
        for ck in child.topo():
            if child.is_sink(ck):
                for resolved_id in resolve_node_outputs(sub_slug, ck, visited):
                    if resolved_id not in out_ids:
                        out_ids.append(resolved_id)
        return out_ids

    # Map any incoming predecessors placed on a `subplan` wrapper to that subplan's roots
    inherited_root_cross_preds: dict[str, list[str]] = {}
    for p_slug in plan_order:
        p_obj = plans_by_slug[p_slug]
        for key in p_obj.topo():
            node = p_obj.nodes[key]
            if node.get("kind") != "subplan":
                continue
            sub_slug = str(node.get("subplan") or "")
            if sub_slug not in plans_by_slug:
                continue
            wrapper_preds: list[str] = []
            for pred in p_obj.local_preds(key):
                for rid in resolve_node_outputs(p_slug, pred, set()):
                    if rid not in wrapper_preds:
                        wrapper_preds.append(rid)
            for _, r_slug, r_node in p_obj.remote_preds(key):
                for rid in resolve_node_outputs(r_slug, r_node, set()):
                    if rid not in wrapper_preds:
                        wrapper_preds.append(rid)
            if wrapper_preds:
                bucket = inherited_root_cross_preds.setdefault(sub_slug, [])
                for wid in wrapper_preds:
                    if wid not in bucket:
                        bucket.append(wid)

    intra_after: dict[str, list[str]] = {}
    cross_after: dict[str, list[str]] = {}
    unresolved_remotes: dict[str, list[str]] = {}

    for cid, (p_slug, key) in meta_by_comp_id.items():
        p_obj = plans_by_slug[p_slug]
        local_ids: list[str] = []
        cross_ids: list[str] = []
        unresolved: list[str] = []

        raw_local_preds = p_obj.local_preds(key)
        for pred in raw_local_preds:
            if pred not in p_obj.nodes:
                continue
            if p_obj.nodes[pred].get("kind") == "subplan":
                for rid in resolve_node_outputs(p_slug, pred, set()):
                    if rid != cid and rid not in cross_ids:
                        cross_ids.append(rid)
            else:
                mapped = comp_id_map.get((p_slug, pred))
                if mapped and mapped != cid and mapped not in local_ids:
                    local_ids.append(mapped)

        if not raw_local_preds and p_slug in inherited_root_cross_preds:
            for wid in inherited_root_cross_preds[p_slug]:
                if wid != cid and wid not in cross_ids:
                    cross_ids.append(wid)

        for raw_ref, r_slug, r_node in p_obj.remote_preds(key):
            resolved = resolve_node_outputs(r_slug, r_node, set())
            if resolved:
                for rid in resolved:
                    if rid != cid and rid not in cross_ids and rid not in local_ids:
                        cross_ids.append(rid)
            else:
                unresolved.append(raw_ref)

        intra_after[cid] = local_ids
        cross_after[cid] = cross_ids
        unresolved_remotes[cid] = unresolved

    # Topological order & global depth across composite graph
    comp_topo: list[str] = []
    visited_topo: set[str] = set()

    def visit_comp(cid: str) -> None:
        if cid in visited_topo:
            return
        visited_topo.add(cid)
        for pred in intra_after.get(cid, []) + cross_after.get(cid, []):
            if pred in meta_by_comp_id:
                visit_comp(pred)
        comp_topo.append(cid)

    for cid in meta_by_comp_id:
        visit_comp(cid)

    comp_depth: dict[str, int] = {}
    comp_succ: dict[str, list[str]] = {cid: [] for cid in comp_topo}
    for cid in comp_topo:
        preds = [
            p
            for p in (intra_after.get(cid, []) + cross_after.get(cid, []))
            if p in comp_depth
        ]
        comp_depth[cid] = 1 + max((comp_depth[p] for p in preds), default=-1)
        for pred in preds:
            comp_succ[pred].append(cid)

    composite_nodes: list[dict[str, Any]] = []
    done_by_cid: dict[str, bool] = {}
    for cid in comp_topo:
        p_slug, key = meta_by_comp_id[cid]
        p_obj = plans_by_slug[p_slug]
        is_comp_sink = not comp_succ[cid]
        exported = _export_single_node(
            p_obj,
            key,
            node_id=cid,
            depth_val=comp_depth[cid],
            sink=is_comp_sink,
            after_ids=intra_after[cid],
            cross_plan_after_ids=cross_after[cid],
            unresolved_remote=unresolved_remotes[cid],
            group_obj=group_by_slug[p_slug],
        )
        done_by_cid[cid] = exported["state"] == "done"
        composite_nodes.append(exported)

    # Critical path to each composite sink across all composite edges
    memo_cp: dict[str, list[str]] = {}

    def longest_unfinished(cid: str) -> list[str]:
        if cid not in memo_cp:
            if done_by_cid.get(cid, False):
                memo_cp[cid] = []
            else:
                best: list[str] = []
                for pred in intra_after.get(cid, []) + cross_after.get(cid, []):
                    if pred in meta_by_comp_id:
                        chain = longest_unfinished(pred)
                        if len(chain) > len(best):
                            best = chain
                memo_cp[cid] = best + [cid]
        return memo_cp[cid]

    node_by_cid = {n["id"]: n for n in composite_nodes}
    composite_sinks: list[dict[str, Any]] = []
    for cid in comp_topo:
        if not comp_succ[cid]:
            n_obj = node_by_cid[cid]
            composite_sinks.append(
                {
                    "id": cid,
                    "title": n_obj["title"],
                    "state": n_obj["state"],
                    "path": longest_unfinished(cid),
                    "link": n_obj["link"],
                }
            )

    # Aggregate REQ/GAP coverage across all participating plans
    all_reqs: list[str] = []
    all_gaps: list[str] = []
    all_covered: set[str] = set()
    for p_slug in plan_order:
        p_obj = plans_by_slug[p_slug]
        for r in p_obj.spec_requirements():
            if r not in all_reqs:
                all_reqs.append(r)
        for g in p_obj.pair_gaps():
            if g not in all_gaps:
                all_gaps.append(g)
        for n in p_obj.nodes.values():
            all_covered.update(n.get("implements") or [])

    cov_stats = {
        "reqTotal": len(all_reqs),
        "reqCovered": sum(1 for r in all_reqs if r in all_covered),
        "gapTotal": len(all_gaps),
        "gapCovered": sum(1 for g in all_gaps if g in all_covered),
    }
    return composite_nodes, composite_sinks, cov_stats


def build_artifact_dict(plan: "Plan", *, slug: str | None = None) -> dict[str, Any]:
    artifact_slug = normalize_artifact_slug(slug) if slug else default_slug_for_plan(plan)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    sources: list[dict[str, Any]] = []
    seen_source_uris: set[str] = set()
    _append_plan_sources(sources, seen_source_uris, plan, now_iso)

    succ = plan.successors()
    topo_keys = plan.topo()

    depth: dict[str, int] = {}
    for key in topo_keys:
        preds = [p for p in plan.local_preds(key) if p in depth]
        depth[key] = 1 + max((depth[p] for p in preds), default=-1)

    nodes_out: list[dict[str, Any]] = []
    for key in topo_keys:
        nodes_out.append(
            _export_single_node(
                plan,
                key,
                node_id=key,
                depth_val=depth[key],
                sink=not succ[key],
                after_ids=plan.local_preds(key),
            )
        )

    sinks_out: list[dict[str, Any]] = []
    for key in topo_keys:
        if not succ[key]:
            delivery = plan.latest_delivery(key)
            sinks_out.append(
                {
                    "id": key,
                    "title": plan.nodes[key]["title"],
                    "state": plan.state(key),
                    "path": plan.critical_path(key),
                    "link": delivery.get("link") if (delivery and plan.delivered(key)) else None,
                }
            )

    composite = _build_composite_federation(plan, sources, seen_source_uris, now_iso)
    has_composite = composite is not None

    if composite is not None:
        composite_nodes, composite_sinks, cov_stats = composite
        metric_nodes = composite_nodes
        req_total = cov_stats["reqTotal"]
        req_covered = cov_stats["reqCovered"]
        gap_total = cov_stats["gapTotal"]
        gap_covered = cov_stats["gapCovered"]
    else:
        composite_nodes = []
        composite_sinks = []
        metric_nodes = nodes_out
        reqs = plan.spec_requirements()
        gaps = plan.pair_gaps()
        covered = {item for n in plan.nodes.values() for item in (n.get("implements") or [])}
        req_total = len(reqs)
        req_covered = sum(1 for r in reqs if r in covered)
        gap_total = len(gaps)
        gap_covered = sum(1 for g in gaps if g in covered)

    # Three kinds of figure are kept apart. The total holds costs that a session's own record or
    # a review receipt states at list price for metered work. A list-price estimate of a
    # subscription session, where nothing was charged, has its own field. So does a figure a
    # dispatcher typed for a delivery with no measurement.
    total_cost = 0.0
    has_cost = False
    estimate_cost = 0.0
    has_estimate = False
    typed_cost = 0.0
    has_typed = False
    total_rounds = 0
    total_pushbacks = 0
    for item in metric_nodes:
        rec = item.get("receipt") or {}
        total_rounds += int(rec.get("rounds") or 0)
        total_pushbacks += int(rec.get("pushbacks") or 0)
        if rec.get("costUsd") is not None and rec.get("charged") is False:
            has_estimate = True
            estimate_cost += float(rec["costUsd"])
        elif rec.get("costUsd") is not None:
            has_cost = True
            total_cost += float(rec["costUsd"])
        elif rec.get("typedCostUsd") is not None:
            has_typed = True
            typed_cost += float(rec["typedCostUsd"])

    total_nodes = len(metric_nodes)
    done_nodes = sum(1 for n in metric_nodes if n["state"] == "done")
    # A node that waits on the owner is not ready for a dispatcher to start.
    ready_nodes = sum(1 for n in metric_nodes if n["state"] == "ready" and not n["yourTurn"])
    claimed_nodes = sum(1 for n in metric_nodes if n["state"] == "claimed")
    your_turn_nodes = sum(1 for n in metric_nodes if n["yourTurn"])

    summary_obj: dict[str, Any] = {
        "totalNodes": total_nodes,
        "doneNodes": done_nodes,
        "readyNodes": ready_nodes,
        "claimedNodes": claimed_nodes,
        "yourTurnNodes": your_turn_nodes,
        "totalCostUsd": round(total_cost, 4) if has_cost else None,
        "totalRounds": total_rounds,
        "totalPushbacks": total_pushbacks,
        "reqTotal": req_total,
        "reqCovered": req_covered,
        "gapTotal": gap_total,
        "gapCovered": gap_covered,
    }
    if has_estimate:
        summary_obj["subscriptionEstimateUsd"] = round(estimate_cost, 4)
    if has_typed:
        summary_obj["dispatcherTypedCostUsd"] = round(typed_cost, 4)
    if has_composite:
        summary_obj["directNodes"] = len(nodes_out)
        summary_obj["subplanCount"] = sum(1 for n in nodes_out if n["kind"] == "subplan")

    default_selected = (
        next((n["id"] for n in metric_nodes if n["yourTurn"]), None)
        or next((n["id"] for n in metric_nodes if n["state"] == "ready"), None)
        or next((n["id"] for n in metric_nodes if n["state"] == "claimed"), None)
        or (metric_nodes[0]["id"] if metric_nodes else None)
    )

    cov_note = (
        f"REQ {req_covered}/{req_total} · GAP {gap_covered}/{gap_total}"
        if (req_total or gap_total)
        else "unspec'd graph"
    )

    title = plan.title or f"Work DAG: {plan.root.name}"
    summary_line = (
        f"{done_nodes}/{total_nodes} nodes done · {ready_nodes} ready · "
        f"{your_turn_nodes} waiting on {plan.owner} ({cov_note})"
    )

    if has_composite:
        seen_insp: set[str] = set()
        inspector_nodes: list[dict[str, Any]] = []
        for item in composite_nodes + nodes_out:
            if item["id"] not in seen_insp:
                seen_insp.add(item["id"])
                inspector_nodes.append(item)

        tabs_items = [
            {"id": "graph", "label": "Composite DAG", "count": len(composite_nodes)},
            {"id": "subplans", "label": "Subplan Rollup", "count": len(nodes_out)},
            {
                "id": "frontier",
                "label": "Dispatch Frontier",
                "count": ready_nodes + your_turn_nodes,
            },
        ]
        graph_frames: list[dict[str, Any]] = [
            {
                "component": "Frame",
                "when": "$state.activeTab === 'graph'",
                "props": {
                    "title": "Composite Federated Dependency Graph",
                    "meta": "all child subplans expanded with dashed cross-plan bridges; click or hover any node to slice its path",
                },
                "children": [
                    {
                        "component": "DagGraph",
                        "props": {
                            "nodes": "$data.compositeNodes",
                            "sinks": "$data.compositeSinks",
                            "selectedNodeId": "$state.selectedNodeId",
                        },
                        "actions": {
                            "onSelectNode": {
                                "op": "set",
                                "path": "selectedNodeId",
                                "value": "$value",
                            }
                        },
                    }
                ],
            },
            {
                "component": "Frame",
                "when": "$state.activeTab === 'subplans'",
                "props": {
                    "title": "Subplan Rollup",
                    "meta": "high-level umbrella tracks and convergence gates",
                },
                "children": [
                    {
                        "component": "DagGraph",
                        "props": {
                            "nodes": "$data.nodes",
                            "sinks": "$data.sinks",
                            "selectedNodeId": "$state.selectedNodeId",
                        },
                        "actions": {
                            "onSelectNode": {
                                "op": "set",
                                "path": "selectedNodeId",
                                "value": "$value",
                            }
                        },
                    }
                ],
            },
            {
                "component": "Frame",
                "when": "$state.activeTab === 'frontier'",
                "props": {
                    "title": "Dispatch Frontier & Bottlenecks",
                    "meta": "actionable leaves and gates across all subplans",
                },
                "children": [
                    {
                        "component": "DagFrontier",
                        "props": {
                            "nodes": "$data.compositeNodes",
                            "selectedNodeId": "$state.selectedNodeId",
                        },
                        "actions": {
                            "onSelectNode": {
                                "op": "set",
                                "path": "selectedNodeId",
                                "value": "$value",
                            }
                        },
                    }
                ],
            },
        ]
        inspector_binding = "$data.inspectorNodes"
        outcome_count = len(composite_sinks)
    else:
        inspector_nodes = []
        tabs_items = [
            {"id": "graph", "label": "DAG Graph", "count": total_nodes},
            {
                "id": "frontier",
                "label": "Dispatch Frontier",
                "count": ready_nodes + your_turn_nodes,
            },
        ]
        graph_frames = [
            {
                "component": "Frame",
                "when": "$state.activeTab === 'graph'",
                "props": {
                    "title": "Topological Dependency Graph",
                    "meta": "click or hover any node to slice its path and inspect verification receipt",
                },
                "children": [
                    {
                        "component": "DagGraph",
                        "props": {
                            "nodes": "$data.nodes",
                            "sinks": "$data.sinks",
                            "selectedNodeId": "$state.selectedNodeId",
                        },
                        "actions": {
                            "onSelectNode": {
                                "op": "set",
                                "path": "selectedNodeId",
                                "value": "$value",
                            }
                        },
                    }
                ],
            },
            {
                "component": "Frame",
                "when": "$state.activeTab === 'frontier'",
                "props": {
                    "title": "Dispatch Frontier & Bottlenecks",
                    "meta": "grouped by immediate actionability",
                },
                "children": [
                    {
                        "component": "DagFrontier",
                        "props": {
                            "nodes": "$data.nodes",
                            "selectedNodeId": "$state.selectedNodeId",
                        },
                        "actions": {
                            "onSelectNode": {
                                "op": "set",
                                "path": "selectedNodeId",
                                "value": "$value",
                            }
                        },
                    }
                ],
            },
        ]
        inspector_binding = "$data.nodes"
        outcome_count = len(sinks_out)

    ui_root: dict[str, Any] = {
        "component": "Stack",
        "props": {"gap": "md"},
        "children": [
            {
                "component": "StatGrid",
                "props": {"columns": 4, "aria-label": "Work DAG summary"},
                "children": [
                    {
                        "component": "StatCard",
                        "props": {
                            "label": "Progress",
                            "value": f"{done_nodes}/{total_nodes}",
                            "note": f"{outcome_count} outcomes",
                            "tone": "ok"
                            if (total_nodes > 0 and done_nodes == total_nodes)
                            else "accent",
                        },
                    },
                    {
                        "component": "StatCard",
                        "props": {
                            "label": "Ready frontier",
                            "value": str(ready_nodes),
                            "note": f"{claimed_nodes} claimed in motion",
                            "tone": "info" if ready_nodes > 0 else "default",
                        },
                    },
                    {
                        "component": "StatCard",
                        "props": {
                            "label": "Your turn",
                            "value": str(your_turn_nodes),
                            "note": f"owner: {plan.owner}",
                            "tone": "warn" if your_turn_nodes > 0 else "default",
                        },
                    },
                    {
                        "component": "StatCard",
                        "props": {
                            "label": "Guardrails & rounds",
                            "value": f"{total_rounds}r / {total_pushbacks}pb",
                            "note": cov_note,
                            "tone": "warn" if total_pushbacks > 0 else "default",
                        },
                    },
                ],
            },
            {
                "component": "Tabs",
                "props": {
                    "aria-label": "Work DAG views",
                    "items": tabs_items,
                    "current": "$state.activeTab",
                },
                "actions": {
                    "onSelect": {
                        "op": "set",
                        "path": "activeTab",
                        "value": "$value",
                    }
                },
            },
            *graph_frames,
            {
                "component": "DagNodeInspector",
                "props": {
                    "nodes": inspector_binding,
                    "selectedNodeId": "$state.selectedNodeId",
                },
                "actions": {
                    "onSelectNode": {
                        "op": "set",
                        "path": "selectedNodeId",
                        "value": "$value",
                    }
                },
            },
        ],
    }

    data_payload: dict[str, Any] = {
        "title": title,
        "owner": plan.owner,
        "updatedAt": now_iso,
        "summary": summary_obj,
        "nodes": nodes_out,
        "sinks": sinks_out,
    }
    if has_composite:
        data_payload["compositeNodes"] = composite_nodes
        data_payload["compositeSinks"] = composite_sinks
        data_payload["inspectorNodes"] = inspector_nodes

    return {
        "schemaVersion": "portal.artifact.v1",
        "moduleId": "artifacts",
        "slug": artifact_slug,
        "title": title,
        "summary": summary_line,
        "state": "published",
        "presentation": "dashboard",
        "purpose": "plan",
        "sources": sources,
        "relations": [],
        "initialState": {
            "activeTab": "graph",
            "selectedNodeId": default_selected,
        },
        "data": data_payload,
        "blocks": [
            {
                "type": "ui",
                "id": "dag-workspace",
                "root": ui_root,
            }
        ],
    }


def do_export_artifact(
    plan: "Plan", *, slug: str | None = None, output: Path | None = None
) -> tuple[int, str]:
    doc = build_artifact_dict(plan, slug=slug)
    rendered = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if output is not None:
        out_path = output.resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered, encoding="utf-8")
        return 0, f"exported {doc['slug']} -> {out_path}"
    return 0, rendered.rstrip("\n")


def _resolve_pnpm(portal_root: Path) -> str | None:
    local_bin = portal_root / "node_modules" / ".bin" / "pnpm"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)
    return shutil.which("pnpm")


def do_sync_portal(
    plan: "Plan",
    *,
    slug: str | None = None,
    output: Path | None = None,
    portal_dir: Path | None = None,
    validate_only: bool = False,
    actor: str = "carbon",
) -> tuple[int, str]:
    out_path = (output or (plan.root / "portal-artifact.json")).resolve()
    doc = build_artifact_dict(plan, slug=slug)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    env_root = os.environ.get("BRAIN_PORTAL_ROOT")
    resolved_portal = (
        portal_dir.resolve()
        if portal_dir is not None
        else (Path(env_root).resolve() if env_root else DEFAULT_PORTAL_DIR)
    )
    pnpm_bin = _resolve_pnpm(resolved_portal)
    if not pnpm_bin:
        return 1, f"pnpm binary not found for Brain Portal at {resolved_portal}"

    val_cmd = [
        pnpm_bin,
        "--dir",
        str(resolved_portal),
        "portalctl",
        "artifact",
        "validate",
        "--file",
        str(out_path),
    ]
    val_proc = subprocess.run(val_cmd, capture_output=True, text=True, check=False)
    if val_proc.returncode != 0:
        err = (val_proc.stderr or val_proc.stdout).strip()
        return val_proc.returncode, f"portalctl artifact validate failed:\n{err}"

    if validate_only:
        return 0, f"validated {doc['slug']} ({out_path})\n{val_proc.stdout.strip()}".strip()

    pub_cmd = [
        pnpm_bin,
        "--dir",
        str(resolved_portal),
        "portalctl",
        "artifact",
        "publish",
        "--file",
        str(out_path),
        "--actor",
        actor,
    ]
    pub_proc = subprocess.run(pub_cmd, capture_output=True, text=True, check=False)
    if pub_proc.returncode != 0:
        err = (pub_proc.stderr or pub_proc.stdout).strip()
        return pub_proc.returncode, f"portalctl artifact publish failed:\n{err}"
    return 0, pub_proc.stdout.strip()
