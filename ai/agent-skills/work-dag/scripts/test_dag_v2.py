#!/usr/bin/env python3
"""Unit test suite for work-dag v2 (dag.py, council.py, portal_export.py, mcp_server.py).

No test launches a model: gate reviews run through fake launchers passed to `do_review_gate`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import council  # noqa: E402
import dag  # noqa: E402
import dashboard  # noqa: E402
import mcp_server  # noqa: E402
import portal_export  # noqa: E402

DAG_CLI = SCRIPT_DIR / "dag.py"
GOOD_META = {
    "subtype": "success",
    "is_error": False,
    "session_id": "sess-1",
    "terminal_reason": "completed",
    "stop_reason": "end_turn",
    "num_turns": 3,
    "total_cost_usd": 0.25,
    "usage": {"input_tokens": 10, "output_tokens": 20},
}


def write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def claim(p_path: Path, node: str, agent: str = "flash-builder") -> tuple[str, str]:
    """Claim a node the supported way and return (token, attempt id)."""
    code, text = dag.do_claim(dag.Plan(p_path), node, agent)
    assert code == 0, text
    return (
        re.search(r"^token: (\S+)$", text, re.M).group(1),
        re.search(r"^attempt: (\S+)$", text, re.M).group(1),
    )


def build(p_path: Path, node: str, artifact: Path, content: str = "ok", **telemetry) -> str:
    """Claim, write the artifact and deliver it with the claim token."""
    token, _ = claim(p_path, node)
    artifact.write_text(content, encoding="utf-8")
    code, text = dag.do_deliver(
        dag.Plan(p_path), node, str(artifact), "built", token=token, **telemetry
    )
    assert code == 0, text
    return token


def cli(p_path: Path, *args: str) -> subprocess.CompletedProcess:
    """Run dag.py as a person would, with the interpreter the suite runs under."""
    return subprocess.run(
        [sys.executable, str(DAG_CLI), str(p_path), *args], capture_output=True, text=True
    )


def task(title: str, after: tuple = ()) -> dict:
    return {"title": title, "kind": "task", "done_when": f"{title} exists", "after": list(after)}


def node_events(p_path: Path, node: str, kind: str) -> list[dict]:
    return [e for e in dag.Plan(p_path).history(node) if e.get("event") == kind]


def run_result(text: str, **meta) -> dict:
    return {
        "text": text,
        "meta": {**GOOD_META, **meta},
        "wall_ms": 5,
        "caught_error": None,
        "timed_out": False,
        "tools": ["Read", "Grep", "Glob"],
        "credential_ref": "test",
    }


def verdict_text(prompt: str, verdict: str = "pass", findings: tuple = (), review: str | None = None) -> str:
    review_id = review or re.search(r"# Gate review `([^`]+)`", prompt).group(1)
    doc = {"review": review_id, "verdict": verdict, "findings": list(findings)}
    return "Inspected the files.\n\n```json\n" + json.dumps(doc) + "\n```\n"


def finding(fid: str, node: str | None, summary: str = "edge case missing") -> dict:
    return {"id": fid, "node": node, "criterion": "done_when", "evidence": "a.txt:1", "summary": summary}


class FakeReviewer:
    """Stands in for council.launch_review; `during` runs while the 'review' is in flight."""

    def __init__(self, verdict: str = "pass", findings: tuple = (), during=None, raw=None):
        self.verdict, self.findings, self.during, self.raw = verdict, findings, during, raw
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.during:
            self.during()
        if self.raw is not None:
            return self.raw(kwargs) if callable(self.raw) else self.raw
        return run_result(verdict_text(kwargs["prompt"], self.verdict, self.findings))


class TestWorkDagV2(unittest.TestCase):
    def setUp(self) -> None:
        self._prev_verifying = os.environ.pop("DAG_VERIFYING", None)
        dag.clear_plan_cache()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)

    def tearDown(self) -> None:
        os.environ.pop("DAG_VERIFYING", None)
        if self._prev_verifying is not None:
            os.environ["DAG_VERIFYING"] = self._prev_verifying
        dag.clear_plan_cache()
        self.tmp.cleanup()

    def gate_plan(self, name: str = "alpha-plan") -> Path:
        """step-a -> step-b -> block-gate -> sink-out, with a real verify on step-a."""
        plan_dir = self.base / name
        self.art_a, self.art_b = plan_dir / "a.txt", plan_dir / "b.txt"
        write_yaml(
            plan_dir / "plan.yaml",
            {
                "title": "Gate and Cascade Test",
                "owner": "carlos",
                "nodes": {
                    "step-a": {"title": "Step A", "kind": "task", "done_when": "a exists", "verify": "test -s a.txt", "after": []},
                    "step-b": {"title": "Step B", "kind": "task", "done_when": "b exists", "after": ["step-a"]},
                    "block-gate": {"title": "Block Gate", "kind": "gate", "done_when": "audited", "after": ["step-b"]},
                    "sink-out": {"title": "Sink", "kind": "task", "done_when": "shipped", "after": ["block-gate"]},
                },
            },
        )
        return plan_dir / "plan.yaml"

    def built_block(self, name: str = "alpha-plan") -> Path:
        p_path = self.gate_plan(name)
        build(p_path, "step-a", self.art_a, "alpha")
        build(p_path, "step-b", self.art_b, "beta")
        return p_path

    def review(self, p_path: Path, reviewer: FakeReviewer) -> tuple[int, str]:
        return dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=reviewer)

    # --- gates complete only through a launched review ----------------------

    def test_gate_completes_only_through_launched_review_and_cascading_pushback(self) -> None:
        p_path = self.gate_plan()
        build(p_path, "step-a", self.art_a, "alpha", model="gemini-flash", tokens=1200, cost_usd=0.0)
        build(p_path, "step-b", self.art_b, "beta")

        # The old alias and self-delivery paths: any caller-supplied name is refused on a gate,
        # and generic delivery cannot complete it, with or without a token.
        for name in ("flash-builder", "different-name-same-process", "unknown"):
            code, msg = dag.do_claim(dag.Plan(p_path), "block-gate", name)
            self.assertEqual(code, 1)
            self.assertIn("review-gate", msg)
        for token in (None, "0" * 32):
            code, msg = dag.do_deliver(dag.Plan(p_path), "block-gate", str(self.art_a), "self-review", token=token)
            self.assertEqual(code, 1)
            self.assertIn("generic delivery cannot complete it", msg)
        # A gate cannot push back on a caller's say-so either.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "by hand")
        self.assertEqual(code, 1)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "ready")
        self.assertEqual(node_events(p_path, "block-gate", "deliver"), [])

        # A launched review reports a finding: the gate stays open and its claim ends.
        code, msg = self.review(p_path, FakeReviewer("findings", (finding("F1", "step-a"),)))
        self.assertEqual(code, 1)
        self.assertIn("reported 1 finding", msg)
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("block-gate"), "ready")
        self.assertNotIn("block-gate", plan.claims())
        (open_f,) = plan.findings("block-gate")[0]
        self.assertIn(open_f["ref"], dag.do_brief(plan, "step-a")[1])

        # The finding authorises the gate's pushback, which cascades through step-b.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "missing edge case in a")
        self.assertEqual(code, 0, msg)
        self.assertIn("cascaded to: step-b", msg)
        reloaded = dag.Plan(p_path)
        self.assertEqual(reloaded.state("step-a"), "ready")
        self.assertEqual(reloaded.state("step-b"), "blocked")
        self.assertEqual(reloaded.state("block-gate"), "blocked")
        self.assertEqual(node_events(p_path, "step-a", "pushback")[-1]["findings"], [open_f["ref"]])
        rec_a = reloaded.node_receipt("step-a")
        self.assertEqual((rec_a["rounds"], rec_a["pushbacks"]), (1, 1))
        self.assertEqual((rec_a["model"], rec_a["tokens"]), ("gemini-flash", 1200))
        self.assertIsNone(rec_a["deliveredAt"])

        # Repair, redeliver, and a later launched review passes: the gate completes.
        build(p_path, "step-a", self.art_a, "alpha with the edge case")
        rec_a2 = dag.Plan(p_path).node_receipt("step-a")
        self.assertEqual((rec_a2["rounds"], rec_a2["pushbacks"]), (2, 1))
        self.assertIsNotNone(rec_a2["deliveredAt"])
        build(p_path, "step-b", self.art_b, "beta")
        reviewer = FakeReviewer("pass")
        code, msg = self.review(p_path, reviewer)
        self.assertEqual(code, 0, msg)
        self.assertIn(open_f["ref"], reviewer.calls[0]["prompt"])
        done = dag.Plan(p_path)
        self.assertEqual(done.state("block-gate"), "done")
        self.assertEqual(done.state("sink-out"), "ready")
        self.assertEqual(done.findings("block-gate"), ([], []))
        self.assertEqual(node_events(p_path, "block-gate", "review")[-1]["closes"], [open_f["ref"]])

    def test_review_pass_records_derived_inputs_and_receipt(self) -> None:
        p_path = self.built_block()
        reviewer = FakeReviewer("pass")
        code, msg = self.review(p_path, reviewer)
        self.assertEqual(code, 0, msg)
        self.assertIn("now ready: sink-out", msg)

        # The engine, not the caller, chose the inputs: both block nodes, by content.
        call = reviewer.calls[0]
        digest_a = hashlib.sha256(b"alpha").hexdigest()
        self.assertIn(str(self.art_a), call["prompt"])
        self.assertIn(digest_a[:12], call["prompt"])
        self.assertIn(str(p_path.parent), call["add_dirs"])

        (delivery,) = node_events(p_path, "block-gate", "deliver")
        (event,) = node_events(p_path, "block-gate", "review")
        receipt = json.loads(Path(delivery["link"]).read_text(encoding="utf-8"))
        self.assertEqual(delivery["review"], event["review"])
        self.assertEqual(delivery["attempt"], event["attempt"])
        self.assertEqual(receipt["outcome"], "pass")
        self.assertEqual([n["node"] for n in receipt["inputs"]["work"]], ["step-a", "step-b"])
        self.assertEqual(receipt["inputs"]["work"][0]["link"]["sha256"], digest_a)
        self.assertEqual(receipt["inputs_digest"], event["inputs_digest"])
        self.assertEqual(receipt["terminal"]["session_id"], "sess-1")
        self.assertEqual(receipt["terminal"]["subtype"], "success")
        self.assertEqual(receipt["launcher"]["tools"], ["Read", "Grep", "Glob"])
        self.assertTrue(Path(receipt["output_markdown"]).is_file())

        plan = dag.Plan(p_path)
        rec = plan.node_receipt("block-gate")
        self.assertEqual((rec["model"], rec["costUsd"], rec["tokens"]), ("claude-fable-5-2", 0.25, 30))
        self.assertFalse([w for w in plan.check()[1] if "block-gate" in w])
        # A second review of a delivered gate is refused, and a tampered receipt is flagged.
        self.assertEqual(self.review(p_path, FakeReviewer("pass"))[0], 1)
        Path(delivery["link"]).write_text(json.dumps({**receipt, "outcome": "edited"}), encoding="utf-8")
        self.assertTrue([w for w in dag.Plan(p_path).check()[1] if "changed since the review" in w])

    def test_execution_failures_and_malformed_verdicts_leave_review_incomplete(self) -> None:
        p_path = self.built_block()

        def good(kw: dict, **doc) -> str:
            return verdict_text(kw["prompt"], **doc)

        def boom(kw: dict) -> dict:
            raise RuntimeError("launcher crashed")

        f_ok = finding("F1", "step-a")
        cases = {
            "timeout": {"text": "", "meta": {}, "timed_out": True},
            "execution error": {"text": "", "meta": {}, "caught_error": "ProcessError: exit 1"},
            "launcher raised": boom,
            "launcher returned nothing": lambda kw: None,
            "error subtype": lambda kw: run_result(good(kw), subtype="error_max_turns", is_error=True),
            "flagged error": lambda kw: run_result(good(kw), is_error=True),
            # A plausible pass with no terminal metadata must not default to success.
            "absent metadata": lambda kw: {"text": good(kw), "meta": {}},
            "absent is_error": lambda kw: {"text": good(kw), "meta": {"subtype": "success", "session_id": "s"}},
            "no session": lambda kw: run_result(good(kw), session_id=None),
            "cut short": lambda kw: run_result(good(kw), terminal_reason="max_turns"),
            "empty output": run_result(""),
            "no verdict block": run_result("Everything looks fine. PASS"),
            "invalid json": run_result("```json\n{not json}\n```"),
            "other review id": lambda kw: run_result(good(kw, review="review-other")),
            "pass with findings": lambda kw: run_result(good(kw, verdict="pass", findings=(f_ok,))),
            "findings without any": lambda kw: run_result(good(kw, verdict="findings")),
            "unknown verdict": lambda kw: run_result(good(kw, verdict="approve")),
            "unknown node": lambda kw: run_result(good(kw, verdict="findings", findings=(finding("F1", "sink-out"),))),
            "finding without evidence": lambda kw: run_result(
                good(kw, verdict="findings", findings=({**f_ok, "evidence": " "},))
            ),
        }
        for count, (label, raw) in enumerate(cases.items(), 1):
            with self.subTest(label):
                code, msg = self.review(p_path, FakeReviewer(raw=raw))
                self.assertEqual(code, 1)
                self.assertIn("is incomplete", msg)
                plan = dag.Plan(p_path)
                self.assertEqual(plan.state("block-gate"), "ready")
                self.assertNotIn("block-gate", plan.claims())
                self.assertEqual(plan.findings("block-gate"), ([], []))
                reviews = node_events(p_path, "block-gate", "review")
                self.assertEqual(len(reviews), count)
                self.assertEqual(reviews[-1]["outcome"], "incomplete")
                self.assertTrue(Path(reviews[-1]["receipt"]).is_file())
        self.assertEqual(node_events(p_path, "block-gate", "deliver"), [])
        # None of those failures passed the gate or counted against the work.
        code, msg = self.review(p_path, FakeReviewer("pass"))
        self.assertEqual(code, 0, msg)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "done")

    def test_inputs_or_claim_changed_during_review_make_it_stale(self) -> None:
        p_path = self.built_block()

        # The reviewed file changes while the reviewer runs: its pass cannot certify the new bytes.
        reviewer = FakeReviewer("pass", during=lambda: self.art_b.write_text("beta, edited mid-review"))
        code, msg = self.review(p_path, reviewer)
        self.assertEqual(code, 1)
        self.assertIn("is stale", msg)
        self.assertIn("step-b", msg)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "ready")
        stale = node_events(p_path, "block-gate", "review")[-1]
        self.assertEqual(stale["outcome"], "stale")
        self.assertEqual(json.loads(Path(stale["receipt"]).read_text())["inputs_changed_during_review"], ["step-b"])

        # Findings against inputs that changed mid-review are not registered against the work.
        reviewer = FakeReviewer(
            "findings", (finding("F1", "step-a"),), during=lambda: self.art_a.write_text("alpha, edited")
        )
        self.assertEqual(self.review(p_path, reviewer)[0], 1)
        self.assertEqual(dag.Plan(p_path).findings("block-gate"), ([], []))

        # The review's claim is replaced while it runs: a dispatcher releases it and a newer
        # review completes first. The stale review must not touch the newer attempt's result.
        inner = FakeReviewer("pass")

        def replace() -> None:
            attempt = dag.attempt_of(dag.Plan(p_path).claims()["block-gate"])
            code, text = dag.do_release(dag.Plan(p_path), "block-gate", "reviewer lost", attempt=attempt)
            assert code == 0, text
            code, text = self.review(p_path, inner)
            assert code == 0, text

        code, msg = self.review(p_path, FakeReviewer("pass", during=replace))
        self.assertEqual(code, 1)
        self.assertIn("released or replaced", msg)
        (delivery,) = node_events(p_path, "block-gate", "deliver")
        reviews = node_events(p_path, "block-gate", "review")
        self.assertEqual([r["outcome"] for r in reviews[-2:]], ["pass", "stale"])
        self.assertEqual(delivery["review"], reviews[-2]["review"])
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "done")

    def test_unchanged_rerun_cannot_erase_a_finding(self) -> None:
        p_path = self.built_block()
        first = FakeReviewer("findings", (finding("F1", "step-a"), finding("F2", "step-b")))
        self.assertEqual(self.review(p_path, first)[0], 1)
        f1, f2 = (f["ref"] for f in dag.Plan(p_path).findings("block-gate")[0])

        # Asking again with nothing changed launches nothing and clears nothing.
        eager = FakeReviewer("pass")
        code, msg = self.review(p_path, eager)
        self.assertEqual(code, 1)
        self.assertIn("Asking again does not clear a finding", msg)
        self.assertEqual(eager.calls, [])

        # Redelivering the same bytes of step-a is not a repair; step-b is really changed.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "F1")
        self.assertEqual(code, 0, msg)
        build(p_path, "step-a", self.art_a, "alpha")
        build(p_path, "step-b", self.art_b, "beta, repaired")
        code, msg = self.review(p_path, eager)
        self.assertEqual(code, 1)
        self.assertIn(f1, msg)
        self.assertNotIn(f2, msg)
        self.assertEqual(eager.calls, [])
        self.assertEqual(len(dag.Plan(p_path).findings("block-gate")[0]), 2)
        # F2's work changed, so it no longer authorises a pushback; it awaits re-review.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-b", "block-gate", "F2")[0], 1)

        # Only evidence closes F1 without a repair, and the owner's operation records it.
        evidence = p_path.parent / "rebuttal.md"
        code, _ = dag.do_resolve_finding(dag.Plan(p_path), "block-gate", "F1", "invalid", str(evidence), "not a defect")
        self.assertEqual(code, 1)
        evidence.write_text("a.txt:1 handles the edge case; reproduction attached", encoding="utf-8")
        code, _ = dag.do_resolve_finding(dag.Plan(p_path), "block-gate", "F1", "invalid", str(evidence), " ")
        self.assertEqual(code, 1)
        code, msg = dag.do_resolve_finding(dag.Plan(p_path), "block-gate", "F1", "invalid", str(evidence), "not a defect")
        self.assertEqual(code, 0, msg)
        (resolved,) = node_events(p_path, "block-gate", "finding_resolved")
        self.assertEqual((resolved["finding"], resolved["by"]), (f1, "carlos"))
        self.assertTrue(resolved["evidence_identity"]["sha256"])

        code, msg = self.review(p_path, eager)
        self.assertEqual(code, 0, msg)
        self.assertEqual(len(eager.calls), 1)
        self.assertIn("Resolved by carlos as invalid", eager.calls[0]["prompt"])
        self.assertEqual(node_events(p_path, "block-gate", "review")[-1]["closes"], [f2])
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "done")

    def test_block_level_finding_reopens_work_through_the_gate(self) -> None:
        p_path = self.built_block()
        whole = FakeReviewer("findings", (finding("F1", None, "a and b disagree on the format"),))
        self.assertEqual(self.review(p_path, whole)[0], 1)
        eager = FakeReviewer("pass")
        self.assertEqual(self.review(p_path, eager)[0], 1)
        self.assertEqual(eager.calls, [])
        # A finding on the block as a whole lets the gate reopen a node of that block for repair.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-b", "block-gate", "F1: formats disagree")
        self.assertEqual(code, 0, msg)
        build(p_path, "step-b", self.art_b, "beta, in a's format")
        code, msg = self.review(p_path, eager)
        self.assertEqual(code, 0, msg)
        self.assertEqual(dag.Plan(p_path).findings("block-gate"), ([], []))

    # --- delivery, release and pushback belong to the live attempt ----------

    def test_delivery_requires_the_live_claim(self) -> None:
        p_path = self.gate_plan()
        self.art_a.write_text("alpha", encoding="utf-8")
        self.art_b.write_text("beta", encoding="utf-8")

        def deliver(node: str, art: Path, token: str | None, **kw) -> tuple[int, str]:
            return dag.do_deliver(dag.Plan(p_path), node, str(art), "built", token=token, **kw)

        # No claim, then a claim with no or the wrong token.
        self.assertIn("no live claim", deliver("step-a", self.art_a, None)[1])
        self.assertEqual(deliver("step-a", self.art_a, "f" * 32)[0], 1)
        token_a, attempt_a = claim(p_path, "step-a")
        self.assertIn("--token", deliver("step-a", self.art_a, None)[1])
        self.assertIn("another attempt", deliver("step-a", self.art_a, "f" * 32)[1])
        self.assertEqual(node_events(p_path, "step-a", "deliver"), [])
        self.assertNotIn(token_a, (p_path.parent / "runs.jsonl").read_text(encoding="utf-8"))

        # The live claim delivers, with ordinary verification and telemetry intact.
        code, msg = deliver("step-a", self.art_a, token_a, model="gemini-flash", tokens=7, cost_usd=0.01)
        self.assertEqual(code, 0, msg)
        self.assertIn("now ready: step-b", msg)
        rec = dag.Plan(p_path).node_receipt("step-a")
        self.assertEqual((rec["agent"], rec["model"], rec["tokens"], rec["costUsd"]), ("flash-builder", "gemini-flash", 7, 0.01))
        self.assertEqual((rec["verifyCmd"], rec["verifyOkAtDelivery"]), ("test -s a.txt", True))
        (delivery,) = node_events(p_path, "step-a", "deliver")
        self.assertEqual(delivery["attempt"], attempt_a)

        # A repeated delivery from the same attempt changes nothing.
        code, msg = deliver("step-a", self.art_b, token_a)
        self.assertEqual(code, 1)
        self.assertIn("already delivered", msg)
        self.assertEqual(node_events(p_path, "step-a", "deliver"), [delivery])

        # A released attempt cannot deliver, nor can it act once a newer attempt holds the node.
        token_b1, attempt_b1 = claim(p_path, "step-b")
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", "giving up", token=token_b1)[0], 0)
        self.assertIn("was released", deliver("step-b", self.art_b, token_b1)[1])
        token_b2, _ = claim(p_path, "step-b", "flash-builder-2")
        self.assertIn("another attempt", deliver("step-b", self.art_b, token_b1)[1])
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", "late", token=token_b1)[0], 1)
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", "late", attempt=attempt_b1)[0], 1)
        self.assertEqual(dag.Plan(p_path).claims()["step-b"]["agent"], "flash-builder-2")
        self.assertEqual(deliver("step-b", self.art_b, token_b2)[0], 0)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "ready")

    def test_claim_replaced_during_verification_cannot_deliver(self) -> None:
        plan_dir = self.base / "race-plan"
        p_path = plan_dir / "plan.yaml"
        node = {"title": "Slow", "kind": "task", "done_when": "out exists", "after": []}
        write_yaml(p_path, {"title": "Race", "owner": "carlos", "nodes": {"slow": dict(node)}})
        out = plan_dir / "out.txt"
        out.write_text("result", encoding="utf-8")
        token, attempt = claim(p_path, "slow", "first")
        # While the first attempt's verify runs, a dispatcher releases it and a newer attempt
        # claims the node, through the real CLI and the real lock.
        cli = f"{sys.executable} {DAG_CLI} {p_path}"
        node["verify"] = (
            f"test -f swapped || ( touch swapped && {cli} release slow --attempt {attempt} "
            f"&& {cli} claim slow --agent newer > newer.txt )"
        )
        write_yaml(p_path, {"title": "Race", "owner": "carlos", "nodes": {"slow": node}})

        code, msg = dag.do_deliver(dag.Plan(p_path), "slow", str(out), "late result", token=token)
        self.assertEqual(code, 1)
        self.assertIn("claim changed while slow was being verified", msg)
        plan = dag.Plan(p_path)
        self.assertEqual(node_events(p_path, "slow", "deliver"), [])
        self.assertEqual(plan.claims()["slow"]["agent"], "newer")

        newer = re.search(r"^token: (\S+)$", (plan_dir / "newer.txt").read_text(), re.M).group(1)
        code, msg = dag.do_deliver(dag.Plan(p_path), "slow", str(out), "current result", token=newer)
        self.assertEqual(code, 0, msg)
        (delivery,) = node_events(p_path, "slow", "deliver")
        self.assertEqual((delivery["agent"], delivery["note"]), ("newer", "current result"))

    def test_release_and_pushback_are_fenced_to_the_live_attempt(self) -> None:
        p_path = self.gate_plan()
        build(p_path, "step-a", self.art_a, "alpha")
        stale_token, stale_attempt = claim(p_path, "step-b", "first-worker")

        # Release needs the holder's token or the live attempt id; neither is guessed for it.
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", None)[0], 1)
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", None, attempt="0" * 12)[0], 1)
        self.assertEqual(dag.do_release(dag.Plan(p_path), "sink-out", None, attempt="legacy")[0], 1)
        code, msg = dag.do_release(dag.Plan(p_path), "step-b", "worker lost", attempt=stale_attempt)
        self.assertEqual(code, 0, msg)
        live_token, live_attempt = claim(p_path, "step-b", "second-worker")

        # The first worker returns late: its pushback and release must not affect the new attempt.
        for token in (stale_token, None, "f" * 32):
            code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "step-b", "late complaint", token)
            self.assertEqual(code, 1)
            self.assertIn("nothing was reopened", msg)
        self.assertEqual(dag.do_release(dag.Plan(p_path), "step-b", "late", token=stale_token)[0], 1)
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("step-a"), "done")
        self.assertEqual(dag.attempt_of(plan.claims()["step-b"]), live_attempt)
        self.assertEqual(node_events(p_path, "step-a", "pushback"), [])

        # The live attempt's pushback works, and the release it causes names that attempt.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "step-b", "a is empty", live_token)
        self.assertEqual(code, 0, msg)
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("step-a"), "ready")
        self.assertNotIn("step-b", plan.claims())
        self.assertEqual(node_events(p_path, "step-a", "pushback")[-1]["attempt"], live_attempt)
        released = node_events(p_path, "step-b", "release")[-1]
        self.assertEqual((released["attempt"], released["via"]), (live_attempt, "pushback"))

    # --- the council seam ----------------------------------------------------

    def test_council_launch_is_read_only_and_never_defaults_to_success(self) -> None:
        seen: dict = {}

        async def fake_query(prompt, **kwargs):
            seen.update(kwargs, prompt=prompt)
            await asyncio.sleep(kwargs["max_turns"] / 100)
            return {"text": "done", "meta": dict(GOOD_META), "wall_ms": 1, "caught_error": None}

        args = dict(prompt="p", system_prompt="s", model="m", effort="high", max_budget_usd=1.0, cwd=self.base)
        with mock.patch.object(council, "run_sdk_query", fake_query), mock.patch.object(
            council, "load_api_key_in_memory", lambda vault, item: ("secret", "test-ref")
        ):
            run = council.launch_review(max_turns=1, timeout_s=5, **args)
            slow = council.launch_review(max_turns=100, timeout_s=0.05, **args)
        self.assertEqual(seen["tools"], ["Read", "Grep", "Glob"])
        self.assertEqual((run["tools"], run["credential_ref"]), (["Read", "Grep", "Glob"], "test-ref"))
        self.assertIsNone(council.terminal_failure(run))
        self.assertTrue(slow["timed_out"])
        self.assertIn("timed out", council.terminal_failure(slow))
        self.assertNotIn("secret", json.dumps(run))

        def no_credential(vault, item):
            raise RuntimeError("authorization prompt dismissed")

        with mock.patch.object(council, "load_api_key_in_memory", no_credential):
            denied = council.launch_review(max_turns=1, timeout_s=5, **args)
        self.assertIn("credential unavailable", council.terminal_failure(denied))
        # What the old receipt treated as success: output with no terminal metadata at all.
        self.assertIsNotNone(council.terminal_failure({"text": "PASS", "meta": {}}))
        self.assertIsNotNone(council.terminal_failure({"text": "PASS", "meta": {"subtype": "success"}}))

    # --- compatibility: subplans, contracts, MCP, dashboard, export, old logs ---

    def test_mcp_dashboard_and_export_follow_the_new_flow(self) -> None:
        p_path = self.gate_plan()
        self.art_a.write_text("alpha", encoding="utf-8")
        plan_arg = {"plan": str(p_path)}
        tools = {t["name"]: t for t in mcp_server.TOOLS}
        self.assertIn("token", tools["deliver"]["inputSchema"]["required"])
        self.assertIn("review_gate", tools)
        owner_only = {"accept", "send_back", "send-back", "resolve_finding", "resolve-finding"}
        self.assertFalse(owner_only & set(tools))

        code, text = mcp_server.call("claim", {**plan_arg, "id": "block-gate", "agent": "reviewer-1"})
        self.assertEqual(code, 1)
        code, text = mcp_server.call("claim", {**plan_arg, "id": "step-a", "agent": "flash-1"})
        self.assertEqual(code, 0, text)
        token = re.search(r"^token: (\S+)$", text, re.M).group(1)
        deliver = {**plan_arg, "id": "step-a", "link": str(self.art_a)}
        self.assertEqual(mcp_server.call("deliver", deliver)[0], 1)
        self.assertEqual(mcp_server.call("deliver", {**deliver, "token": token, "model": "flash"})[0], 0)
        self.assertEqual(mcp_server.call("deliver", {**plan_arg, "id": "block-gate", "link": str(self.art_a)})[0], 1)
        build(p_path, "step-b", self.art_b, "beta")

        # review_gate over MCP reaches the same engine operation (launcher faked; the env flag
        # only keeps the MCP layer from reloading the module that holds the fake).
        reviewer = FakeReviewer("pass")
        os.environ["DAG_VERIFYING"] = "1"
        with mock.patch.object(dag, "default_review_launcher", reviewer):
            code, text = mcp_server.call("review_gate", {**plan_arg, "id": "block-gate", "max_turns": 5})
        os.environ.pop("DAG_VERIFYING")
        self.assertEqual(code, 0, text)
        self.assertEqual(reviewer.calls[0]["max_turns"], 5)

        snap = dashboard.snapshot(p_path)
        states = {n["id"]: n["state"] for n in snap["nodes"]}
        self.assertEqual((states["block-gate"], states["sink-out"]), ("done", "ready"))
        self.assertEqual(snap["errors"], [])
        doc = portal_export.build_artifact_dict(dag.Plan(p_path))
        gate = next(n for n in doc["data"]["nodes"] if n["id"] == "block-gate")
        self.assertEqual((gate["state"], gate["receipt"]["rounds"]), ("done", 1))
        self.assertEqual(json.loads(mcp_server.call("export_artifact", plan_arg)[1])["slug"], doc["slug"])
        self.assertIn("[done   ] block-gate", dag.do_show(dag.Plan(p_path))[1])

    def test_historical_log_without_attempts_stays_readable(self) -> None:
        p_path = self.gate_plan("old-plan")
        self.art_a.write_text("alpha", encoding="utf-8")
        self.art_b.write_text("beta", encoding="utf-8")
        gate_note = p_path.parent / "gate.txt"
        gate_note.write_text("ok", encoding="utf-8")
        old = [
            {"event": "claim", "node": "step-a", "agent": "flash-builder"},
            {"event": "deliver", "node": "step-a", "link": str(self.art_a), "agent": None, "verify_ok": True, "model": "m"},
            {"event": "deliver", "node": "step-b", "link": str(self.art_b), "agent": "b", "verify_ok": True},
            {"event": "claim", "node": "block-gate", "agent": "carbon-reviewer"},
            {"event": "deliver", "node": "block-gate", "link": str(gate_note), "agent": "carbon-reviewer", "verify_ok": True},
            {"event": "claim", "node": "sink-out", "agent": "flash-builder"},
        ]
        (p_path.parent / "runs.jsonl").write_text(
            "".join(json.dumps({**e, "at": "2026-11-10T00:00:00+00:00"}) + "\n" for e in old), encoding="utf-8"
        )
        plan = dag.Plan(p_path)
        self.assertEqual([plan.state(k) for k in plan.topo()], ["done", "done", "done", "claimed"])
        self.assertEqual(plan.node_receipt("step-a")["agent"], "flash-builder")
        self.assertEqual(plan.builder_of("block-gate"), "carbon-reviewer")
        # The old gate delivery still reads as it happened, and is labelled as unreviewed.
        self.assertTrue([w for w in plan.check()[1] if "without a launched-review receipt" in w])
        # The legacy live claim cannot deliver; a dispatcher recovers it explicitly.
        out = p_path.parent / "out.txt"
        out.write_text("ok", encoding="utf-8")
        code, msg = dag.do_deliver(plan, "sink-out", str(out), "old style", token="f" * 32)
        self.assertEqual(code, 1)
        self.assertIn("predates attempt tokens", msg)
        self.assertEqual(dag.do_release(dag.Plan(p_path), "sink-out", "migrate", attempt="legacy")[0], 0)
        build(p_path, "sink-out", out)
        self.assertEqual(dag.Plan(p_path).state("sink-out"), "review")

    def test_subplan_sink_completion_and_diamond_plan_refs(self) -> None:
        # Diamond: root -> {left, right} -> shared-leaf
        shared_dir = self.base / "shared-leaf"
        left_dir = self.base / "left-plan"
        right_dir = self.base / "right-plan"
        root_dir = self.base / "root-plan"

        def leaf(title: str, after: list[str]) -> dict:
            return {"title": title, "kind": "task", "done_when": f"{title} done", "after": after}

        write_yaml(shared_dir / "plan.yaml", {"title": "Shared Leaf", "owner": "carlos", "nodes": {"leaf-out": leaf("Shared Output", [])}})
        write_yaml(left_dir / "plan.yaml", {"title": "Left", "owner": "carlos", "nodes": {"left-task": leaf("Left Task", ["plan://shared-leaf#leaf-out"])}})
        write_yaml(right_dir / "plan.yaml", {"title": "Right", "owner": "carlos", "nodes": {"right-task": leaf("Right Task", ["plan://shared-leaf#leaf-out"])}})
        # root-plan has subplan as a SINK (`sub-right`) and another node depending on plan://left-plan#left-task
        write_yaml(
            root_dir / "plan.yaml",
            {
                "title": "Root",
                "owner": "carlos",
                "nodes": {
                    "sub-right": {"title": "Right Subplan Sink", "kind": "subplan", "subplan": "right-plan", "done_when": "right plan finished", "after": []},
                    "after-left": leaf("Uses Left", ["plan://left-plan#left-task"]),
                },
            },
        )

        root_plan = dag.Plan(root_dir / "plan.yaml")
        hard, _ = root_plan.check()
        self.assertEqual(hard, [])
        # Subplan cannot be claimed directly
        self.assertFalse(root_plan.ready("sub-right"))
        code, _ = dag.do_claim(root_plan, "sub-right", "agent-x")
        self.assertEqual(code, 1)
        self.assertEqual(root_plan.state("sub-right"), "blocked")
        self.assertEqual(root_plan.state("after-left"), "blocked")

        # Complete each child plan the supported way: claim, deliver with the token, accept.
        for folder, node in ((shared_dir, "leaf-out"), (right_dir, "right-task"), (left_dir, "left-task")):
            build(folder / "plan.yaml", node, folder / "out.txt")
            self.assertEqual(dag.do_accept(dag.Plan(folder / "plan.yaml"), node)[0], 0)

        dag.clear_plan_cache()
        root_after = dag.Plan(root_dir / "plan.yaml")
        # Sink subplan is automatically done when child sinks are done!
        self.assertTrue(root_after.done("sub-right"))
        self.assertEqual(root_after.state("sub-right"), "done")
        # Cross-plan dependent node is now ready!
        self.assertEqual(root_after.state("after-left"), "ready")

    def test_cross_plan_cycle_detected_as_hard_error(self) -> None:
        p1 = self.base / "cycle-one"
        p2 = self.base / "cycle-two"
        write_yaml(
            p1 / "plan.yaml",
            {"title": "Cycle 1", "nodes": {"n-one": {"title": "N1", "kind": "subplan", "subplan": "cycle-two", "done_when": "done", "after": []}}},
        )
        write_yaml(
            p2 / "plan.yaml",
            {"title": "Cycle 2", "nodes": {"n-two": {"title": "N2", "kind": "task", "done_when": "done", "after": ["plan://cycle-one#n-one"]}}},
        )
        hard, _ = dag.Plan(p1 / "plan.yaml").check()
        self.assertTrue(any("cross-plan cycle" in h for h in hard), f"Expected cycle in {hard}")

    def test_contracts_slicing_and_validation(self) -> None:
        pdir = self.base / "contract-plan"
        write_yaml(
            pdir / "contracts.yaml",
            {"contracts": {"UserDto": {"fields": ["id", "email"]}, "UnusedDto": {"fields": ["secret"]}}},
        )
        write_yaml(
            pdir / "plan.yaml",
            {
                "title": "Contract Test",
                "nodes": {"build-api": {"title": "Build API", "kind": "task", "contracts": ["UserDto"], "done_when": "api built", "after": []}},
            },
        )
        plan = dag.Plan(pdir / "plan.yaml")
        hard, _ = plan.check()
        self.assertEqual(hard, [])
        code, brief = dag.do_brief(plan, "build-api")
        self.assertEqual(code, 0)
        self.assertIn("## Contracts (1-hop slice)", brief)
        self.assertIn("UserDto", brief)
        self.assertNotIn("UnusedDto", brief)
        self.assertIn("--token", brief)

        # Adding a node referencing an unknown contract fails check()
        dag.do_add(
            pdir / "plan.yaml",
            "bad-node",
            {"title": "Bad", "kind": "task", "done_when": "done", "contracts": ["MissingContract"], "after": ["build-api"]},
        )
        hard2, _ = dag.Plan(pdir / "plan.yaml").check()
        self.assertTrue(any("MissingContract" in h for h in hard2))

    def test_torn_trailing_jsonl_line_and_portal_export(self) -> None:
        pdir = self.base / "2026-11-10-export-test"
        write_yaml(
            pdir / "plan.yaml",
            {"title": "Export Test", "owner": "carlos", "nodes": {"only-node": {"title": "Only Node", "kind": "task", "done_when": "done", "after": []}}},
        )
        # Write one valid event and one torn trailing line
        (pdir / "runs.jsonl").write_text(
            json.dumps({"event": "claim", "node": "only-node", "agent": "flash-1", "at": "2026-11-10T00:00:00Z"})
            + "\n"
            + '{"event": "deliver", "node": "only-no',
            encoding="utf-8",
        )
        plan = dag.Plan(pdir / "plan.yaml")
        self.assertEqual(plan.state("only-node"), "claimed")

        doc = portal_export.build_artifact_dict(plan)
        self.assertEqual(doc["schemaVersion"], "portal.artifact.v1")
        self.assertEqual(doc["slug"], "dag-2026-11-10-export-test")
        self.assertEqual(doc["presentation"], "dashboard")
        self.assertEqual(doc["purpose"], "plan")
        self.assertGreaterEqual(len(doc["sources"]), 2)
        self.assertTrue(all(s["digest"].startswith("sha256:") for s in doc["sources"]))
        self.assertEqual(doc["initialState"]["activeTab"], "graph")
        self.assertEqual(doc["initialState"]["selectedNodeId"], "only-node")

        # Verify MCP export_artifact call works too
        code, out = mcp_server.call("export_artifact", {"plan": str(pdir / "plan.yaml")})
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["data"]["nodes"][0]["id"], "only-node")

    def test_umbrella_composite_graph_expansion(self) -> None:
        sub_a = self.base / "2026-11-11-sub-alpha"
        sub_b = self.base / "2026-11-11-sub-beta"
        master = self.base / "2026-11-11-master"

        def task(title: str, done: str, after: list[str]) -> dict:
            return {"title": title, "kind": "task", "done_when": done, "after": after}

        write_yaml(
            sub_a / "plan.yaml",
            {
                "title": "Alpha Track — Core",
                "owner": "carlos",
                "nodes": {"alpha-leaf": task("Alpha Leaf", "alpha built", []), "alpha-sink": task("Alpha Sink", "alpha shipped", ["alpha-leaf"])},
            },
        )
        write_yaml(
            sub_b / "plan.yaml",
            {
                "title": "Beta Track — App",
                "owner": "carlos",
                "nodes": {"beta-consumer": task("Beta Consumer", "beta consumes alpha", ["plan://2026-11-11-sub-alpha#alpha-leaf"])},
            },
        )
        write_yaml(
            master / "plan.yaml",
            {
                "title": "Umbrella Master Plan",
                "owner": "carlos",
                "nodes": {
                    "track-a": {"title": "Subplan Alpha", "kind": "subplan", "subplan": "2026-11-11-sub-alpha", "done_when": "alpha complete", "after": []},
                    "track-b": {"title": "Subplan Beta", "kind": "subplan", "subplan": "2026-11-11-sub-beta", "done_when": "beta complete", "after": []},
                    "master-gate": {"title": "Master Convergence Gate", "kind": "gate", "done_when": "all tracks converged", "after": ["track-a", "track-b"]},
                },
            },
        )

        doc = portal_export.build_artifact_dict(dag.Plan(master / "plan.yaml"))
        comp = doc["data"]["compositeNodes"]
        by_id = {n["id"]: n for n in comp}
        self.assertEqual(set(by_id.keys()), {"alpha-leaf", "alpha-sink", "beta-consumer", "master-gate"})
        self.assertEqual(by_id["beta-consumer"]["crossPlanAfter"], ["alpha-leaf"])
        self.assertEqual(set(by_id["master-gate"]["crossPlanAfter"]), {"alpha-sink", "beta-consumer"})
        self.assertEqual(by_id["master-gate"]["depth"], 2)
        self.assertEqual(doc["data"]["summary"]["totalNodes"], 4)
        # A gate over subplans still refuses review until its tracks are done.
        code, msg = dag.do_review_gate(dag.Plan(master / "plan.yaml"), "master-gate", launcher=FakeReviewer())
        self.assertEqual(code, 1)
        self.assertIn("not ready", msg)

    # --- the owner's send-back (review finding F1) ----------------------------

    def test_owner_send_back_reopens_the_shown_outcome_and_its_predecessors(self) -> None:
        p_path = self.built_block()
        self.assertEqual(self.review(p_path, FakeReviewer("pass"))[0], 0)
        out = p_path.parent / "out.txt"
        build(p_path, "sink-out", out, "shipped v1")
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("sink-out"), "review")
        shown = dag.attempt_of(plan.latest_delivery("sink-out"))
        self.assertIn(f"send-back sink-out --attempt {shown}", dag.do_review(plan)[1])
        self.assertIn(f"delivery attempt {shown}", dag.do_show(plan)[1])

        # Refused with nothing written: not an outcome, no reason, no attempt, another attempt.
        for node, attempt, reason in (
            ("step-b", shown, "wrong"),
            ("sink-out", shown, " "),
            ("sink-out", None, "wrong"),
            ("sink-out", "0" * 12, "wrong"),
        ):
            code, msg = dag.do_send_back(dag.Plan(p_path), node, attempt, reason)
            self.assertEqual(code, 1, msg)
        self.assertEqual(node_events(p_path, "sink-out", "pushback"), [])

        # The owner's send-back, through the real CLI, reopens the delivery it names.
        sent = cli(p_path, "send-back", "sink-out", "--attempt", shown, "--reason", "a.txt lacks the edge case")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("sink-out"), "ready")
        (event,) = node_events(p_path, "sink-out", "pushback")
        self.assertEqual((event["by"], event["via"], event["delivery_attempt"]), ("carlos", "send-back", shown))
        self.assertIn("by carlos: a.txt lacks the edge case", dag.do_brief(plan, "sink-out")[1])
        # Repeating it, or accepting what was sent back, changes nothing.
        self.assertEqual(dag.do_send_back(dag.Plan(p_path), "sink-out", shown, "again")[0], 1)
        self.assertEqual(dag.do_accept(dag.Plan(p_path), "sink-out")[0], 1)

        # The reopened outcome's claim reopens the affected predecessor, through the gate.
        token, _ = claim(p_path, "sink-out", "dispatcher")
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "sink-out", "edge case missing", token)
        self.assertEqual(code, 0, msg)
        self.assertIn("cascaded to: step-b, block-gate", msg)
        plan = dag.Plan(p_path)
        self.assertEqual([plan.state(k) for k in plan.topo()], ["ready", "blocked", "blocked", "blocked"])
        self.assertNotIn("sink-out", plan.claims())

        # Rework: the reopened gate still completes only through a launched review.
        build(p_path, "step-a", self.art_a, "alpha with the edge case")
        build(p_path, "step-b", self.art_b, "beta")
        self.assertEqual(dag.do_deliver(dag.Plan(p_path), "block-gate", str(self.art_a), "x", token=token)[0], 1)
        self.assertEqual(dag.Plan(p_path).state("sink-out"), "blocked")
        self.assertEqual(self.review(p_path, FakeReviewer("pass"))[0], 0)
        build(p_path, "sink-out", out, "shipped v2")
        newer = dag.attempt_of(dag.Plan(p_path).latest_delivery("sink-out"))
        self.assertNotEqual(newer, shown)

        # A late send-back or acceptance naming the first delivery cannot touch the newer result.
        code, msg = dag.do_send_back(dag.Plan(p_path), "sink-out", shown, "late")
        self.assertEqual(code, 1)
        self.assertIn("newer result", msg)
        self.assertEqual(dag.do_accept(dag.Plan(p_path), "sink-out", shown)[0], 1)
        self.assertEqual(len(node_events(p_path, "sink-out", "pushback")), 1)
        self.assertEqual(node_events(p_path, "sink-out", "accept"), [])
        self.assertEqual(dag.Plan(p_path).state("sink-out"), "review")

        code, msg = dag.do_accept(dag.Plan(p_path), "sink-out", newer)
        self.assertEqual(code, 0, msg)
        self.assertEqual(node_events(p_path, "sink-out", "accept")[-1]["delivery_attempt"], newer)
        self.assertEqual(dag.Plan(p_path).state("sink-out"), "done")
        code, msg = dag.do_send_back(dag.Plan(p_path), "sink-out", newer, "changed my mind")
        self.assertEqual(code, 1)
        self.assertIn("acceptance stands", msg)

    def test_owner_send_back_of_a_gate_outcome_is_a_finding_on_its_block(self) -> None:
        plan_dir = self.base / "gate-sink"
        p_path = plan_dir / "plan.yaml"
        gate_node = {"title": "Final", "kind": "gate", "done_when": "audited", "after": ["part-a", "part-b"]}
        write_yaml(
            p_path,
            {"title": "Gate outcome", "owner": "carlos", "nodes": {"part-a": task("A"), "part-b": task("B"), "final-gate": gate_node}},
        )
        art_a, art_b = plan_dir / "a.txt", plan_dir / "b.txt"
        build(p_path, "part-a", art_a, "alpha")
        build(p_path, "part-b", art_b, "beta")

        def gate(reviewer: FakeReviewer) -> tuple[int, str]:
            return dag.do_review_gate(dag.Plan(p_path), "final-gate", launcher=reviewer)

        self.assertEqual(gate(FakeReviewer("pass"))[0], 0)
        plan = dag.Plan(p_path)
        self.assertEqual(plan.state("final-gate"), "review")
        shown = dag.attempt_of(plan.latest_delivery("final-gate"))
        code, msg = dag.do_send_back(plan, "final-gate", shown, "a and b disagree on the format")
        self.assertEqual(code, 0, msg)
        (owner_f,) = dag.Plan(p_path).findings("final-gate")[0]
        self.assertTrue(owner_f["ref"].endswith("#PO"))

        # Nothing changed, so asking the reviewer again launches nothing.
        eager = FakeReviewer("pass")
        self.assertEqual(gate(eager)[0], 1)
        self.assertEqual(eager.calls, [])
        # The owner's finding lets the gate reopen both parallel nodes, with no claim to hold.
        for node in ("part-a", "part-b"):
            code, msg = dag.do_pushback(dag.Plan(p_path), node, "final-gate", "format")
            self.assertEqual(code, 0, msg)
            self.assertIn(owner_f["ref"], dag.do_brief(dag.Plan(p_path), node)[1])
        build(p_path, "part-a", art_a, "alpha, agreed format")
        build(p_path, "part-b", art_b, "beta, agreed format")
        self.assertEqual(gate(eager)[0], 0)
        self.assertIn("a and b disagree on the format", eager.calls[0]["prompt"])
        self.assertEqual(node_events(p_path, "final-gate", "review")[-1]["closes"], [owner_f["ref"]])

        newer = dag.attempt_of(dag.Plan(p_path).latest_delivery("final-gate"))
        self.assertEqual(dag.do_send_back(dag.Plan(p_path), "final-gate", shown, "late")[0], 1)
        self.assertEqual(dag.do_accept(dag.Plan(p_path), "final-gate", newer)[0], 0)
        self.assertEqual(dag.Plan(p_path).state("final-gate"), "done")

    # --- one block finding, several repairs (review finding F3) ---------------

    def test_block_finding_reopens_each_affected_node_but_not_newer_or_unreviewed_work(self) -> None:
        plan_dir = self.base / "parallel-block"
        p_path = plan_dir / "plan.yaml"
        parts = ("part-a", "part-b", "part-c")
        nodes = {name: task(name) for name in parts}
        nodes["block-gate"] = {"title": "Gate", "kind": "gate", "done_when": "audited", "after": list(parts)}
        nodes["sink-out"] = task("Sink", ("block-gate",))
        write_yaml(p_path, {"title": "Parallel block", "owner": "carlos", "nodes": nodes})
        arts = {name: plan_dir / f"{name}.txt" for name in (*parts, "part-d")}
        for name in parts:
            build(p_path, name, arts[name], name)

        def gate(reviewer: FakeReviewer) -> tuple[int, str]:
            return dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=reviewer)

        def push(node: str) -> tuple[int, str]:
            return dag.do_pushback(dag.Plan(p_path), node, "block-gate", "formats disagree")

        raised = (finding("F1", None, "the parts disagree on the format"), finding("F2", "part-c"))
        self.assertEqual(gate(FakeReviewer("findings", raised))[0], 1)
        f1, f2 = (f["ref"] for f in dag.Plan(p_path).findings("block-gate")[0])

        # One retained block finding reopens both affected parallel nodes; no review in between.
        for node in ("part-a", "part-b"):
            code, msg = push(node)
            self.assertEqual(code, 0, msg)
            event = node_events(p_path, node, "pushback")[-1]
            self.assertEqual(event["findings"], [f1])
            self.assertTrue(event["reviewed_work"] and event["delivery_attempt"])
            self.assertIn(f1, dag.do_brief(dag.Plan(p_path), node)[1])
        self.assertEqual(len(node_events(p_path, "block-gate", "review")), 1)
        self.assertEqual(push("part-a")[0], 1)  # already reopened

        # part-a is repaired: that delivery is newer than the finding, which cannot reopen it.
        build(p_path, "part-a", arts["part-a"], "part-a, agreed format")
        code, msg = push("part-a")
        self.assertEqual(code, 1)
        self.assertIn("has changed since", msg)
        self.assertEqual(len(node_events(p_path, "part-a", "pushback")), 1)
        # part-b comes back byte-identical: still the reviewed work, so still reopenable.
        build(p_path, "part-b", arts["part-b"], "part-b")
        self.assertEqual(push("part-b")[0], 0)
        build(p_path, "part-b", arts["part-b"], "part-b, agreed format")

        # Work the review never covered is not reopened by its finding.
        code, msg = dag.do_add(p_path, "part-d", {"title": "D", "done_when": "D exists", "before": ["block-gate"]})
        self.assertEqual(code, 0, msg)
        build(p_path, "part-d", arts["part-d"], "part-d")
        code, msg = push("part-d")
        self.assertEqual(code, 1)
        self.assertIn("no open finding", msg)
        self.assertEqual(node_events(p_path, "part-d", "pushback"), [])

        # A finding the owner closed no longer authorises anything: only F2 still covers part-c.
        evidence = plan_dir / "resolution.md"
        evidence.write_text("the format difference is intended; see the spec", encoding="utf-8")
        code, msg = dag.do_resolve_finding(dag.Plan(p_path), "block-gate", "F1", "requirement-change", str(evidence), "intended")
        self.assertEqual(code, 0, msg)
        self.assertEqual(push("part-c")[0], 0)
        self.assertEqual(node_events(p_path, "part-c", "pushback")[-1]["findings"], [f2])
        build(p_path, "part-c", arts["part-c"], "part-c, repaired")

        reviewer = FakeReviewer("pass")
        code, msg = gate(reviewer)
        self.assertEqual(code, 0, msg)
        self.assertEqual(node_events(p_path, "block-gate", "review")[-1]["closes"], [f2])
        # After the pass no finding is open, so the gate reopens nothing.
        self.assertEqual(push("part-b")[0], 1)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "done")

    # --- what a pass can refer to, and who decides a rebuttal -----------------

    def test_review_refuses_work_it_cannot_fingerprint(self) -> None:
        p_path = self.gate_plan("pinned-plan")
        os.environ["DAG_VERIFYING"] = "1"  # no dashboard refresh, so the patches below persist
        url = "https://example.invalid/step-b"
        real = dag.link_resolves
        with mock.patch.object(dag, "link_resolves", lambda link, root: link == url or real(link, root)):
            build(p_path, "step-a", self.art_a, "alpha")
            token, _ = claim(p_path, "step-b")
            self.assertEqual(dag.do_deliver(dag.Plan(p_path), "step-b", url, "deployed", token=token)[0], 0)

            # A URL with no declared content: nothing a pass could refer to, so nothing launches.
            reviewer = FakeReviewer("pass")
            code, msg = self.review(p_path, reviewer)
            self.assertEqual(code, 1)
            self.assertIn("no content identity", msg)
            self.assertIn(f"step-b: deliverable {url}", msg)
            self.assertEqual((reviewer.calls, node_events(p_path, "block-gate", "review")), ([], []))

            # A declared local snapshot gives the review bytes to refer to.
            (p_path.parent / "b-snapshot.md").write_text("what the page showed", encoding="utf-8")
            doc = yaml.safe_load(p_path.read_text(encoding="utf-8"))
            doc["nodes"]["step-b"]["files"] = ["b-snapshot.md", "not-written.md"]
            tree = p_path.parent / "tree"
            tree.mkdir()
            for name in ("one", "two"):
                (tree / name).write_text(name, encoding="utf-8")
            doc["nodes"]["step-a"]["files"] = ["tree"]
            write_yaml(p_path, doc)
            # A declared tree too large to fingerprint is refused until it is narrowed.
            with mock.patch.object(dag, "MAX_TREE_FILES", 1):
                code, msg = self.review(p_path, reviewer)
                self.assertEqual(code, 1)
                self.assertIn("step-a: declared file", msg)
                self.assertEqual(reviewer.calls, [])
                doc["nodes"]["step-a"]["files"] = ["tree/one"]
                write_yaml(p_path, doc)

                # An absent declared path is an identity too: appearing mid-review makes it stale.
                late = p_path.parent / "not-written.md"
                code, msg = self.review(p_path, FakeReviewer("pass", during=lambda: late.write_text("late")))
                self.assertEqual(code, 1)
                self.assertIn("is stale", msg)
                late.unlink()

                code, msg = self.review(p_path, reviewer)
            self.assertEqual(code, 0, msg)
            self.assertIn("not covered by this pass", msg)
            self.assertIn(url, msg)
            prompt = reviewer.calls[0]["prompt"]
            self.assertIn("NOT COVERED", prompt)
            self.assertIn("absent: the path does not exist", prompt)
            event = node_events(p_path, "block-gate", "review")[-1]
            self.assertEqual(len(event["uncovered"]), 1)
            receipt = json.loads(Path(event["receipt"]).read_text(encoding="utf-8"))
            self.assertEqual(receipt["uncovered_inputs"], event["uncovered"])

    def test_rebuttal_evidence_in_the_deliverable_is_decided_by_the_next_launched_review(self) -> None:
        p_path = self.gate_plan("rebuttal-plan")
        doc = yaml.safe_load(p_path.read_text(encoding="utf-8"))
        doc["nodes"]["step-a"]["files"] = ["a.txt"]
        write_yaml(p_path, doc)
        self.art_a.write_text("alpha", encoding="utf-8")
        handoff = p_path.parent / "a-handoff.md"
        build(p_path, "step-a", handoff, "a.txt is written")
        build(p_path, "step-b", self.art_b, "beta")
        self.assertEqual(self.review(p_path, FakeReviewer("findings", (finding("F1", "step-a"),)))[0], 1)
        (f1,) = dag.Plan(p_path).findings("block-gate")[0]

        def code_sha() -> str:
            work = dag.Plan(p_path).review_manifest("block-gate")["work"]
            return next(n for n in work if n["node"] == "step-a")["declared_files"][0]["sha256"]

        before = code_sha()
        # The builder holds F1 to be wrong. The code stays as it is; the evidence is delivered.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "rebut F1")[0], 0)
        build(p_path, "step-a", handoff, "a.txt is written\n\nOn F1: a.txt:1 handles the edge case; reproduction attached")
        build(p_path, "step-b", self.art_b, "beta")
        reviewer = FakeReviewer("pass")
        code, msg = self.review(p_path, reviewer)
        self.assertEqual(code, 0, msg)
        self.assertEqual(code_sha(), before)
        self.assertIn("evidence that the finding was wrong", reviewer.calls[0]["prompt"])
        # The launched review closed it; nothing was recorded in the owner's name.
        self.assertEqual(node_events(p_path, "block-gate", "review")[-1]["closes"], [f1["ref"]])
        self.assertEqual(node_events(p_path, "block-gate", "finding_resolved"), [])

    # --- the owner's dashboard commands (review finding F2) --------------------

    def test_dashboard_commands_for_the_owner_are_the_ones_the_engine_accepts(self) -> None:
        plan_dir = self.base / "owner-plan"
        p_path = plan_dir / "plan.yaml"
        pick = {"title": "Pick", "kind": "decision", "owner": "carlos", "done_when": "chosen", "after": []}
        write_yaml(p_path, {"title": "Owner turn", "owner": "carlos", "nodes": {"pick": pick, "ship": task("Ship", ("pick",))}})
        choice = plan_dir / "choice.md"
        choice.write_text("option B", encoding="utf-8")

        def run(cmd: str, **fill: str) -> subprocess.CompletedProcess:
            for placeholder, value in fill.items():
                cmd = cmd.replace(placeholder, value)
            argv = shlex.split(cmd)
            self.assertEqual(argv[0], "python3")
            return subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True)

        def shown(node: str) -> dict:
            return next(n for n in dashboard.snapshot(p_path)["nodes"] if n["id"] == node)

        first, then = shown("pick")["steps"]
        # What the page used to show, a delivery with no claim and no token, is refused.
        old = run(then["cmd"].split(" --token")[0], **{"<path or URL>": str(choice)})
        self.assertNotEqual(old.returncode, 0)
        claimed = run(first["cmd"])
        self.assertEqual(claimed.returncode, 0, claimed.stderr)
        token = re.search(r"^token: (\S+)$", claimed.stdout, re.M).group(1)
        held = shown("pick")
        self.assertTrue(held["your_turn"])
        self.assertEqual(held["steps"][0]["cmd"], then["cmd"])
        done = run(then["cmd"], **{"<path or URL>": str(choice), "<token printed by claim>": token})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(dag.Plan(p_path).state("pick"), "done")

        build(p_path, "ship", plan_dir / "out.txt")
        accept, send_back = shown("ship")["steps"]
        self.assertEqual(run(send_back["cmd"], **{"<what is wrong>": "wrong colour"}).returncode, 0)
        self.assertEqual(dag.Plan(p_path).state("ship"), "ready")
        self.assertNotEqual(run(accept["cmd"]).returncode, 0)
        build(p_path, "ship", plan_dir / "out.txt", "v2")
        self.assertEqual(run(shown("ship")["steps"][0]["cmd"]).returncode, 0)
        self.assertEqual(dag.Plan(p_path).state("ship"), "done")

        page = (SCRIPT_DIR / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("x.steps", page)
        self.assertNotIn("deliver ${", page)


if __name__ == "__main__":
    unittest.main()
