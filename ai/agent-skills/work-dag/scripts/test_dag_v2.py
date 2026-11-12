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
import evals  # noqa: E402
import mcp_server  # noqa: E402
import portal_export  # noqa: E402
import telemetry  # noqa: E402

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


HANDOFF = (
    "## Result\nBuilt {node}.\n\n## Evidence\nRan the node's check; it passed.\n\n"
    "## Decisions\nNone.\n\n## Open\nNone.\n\n## Next\nBuild on it.\n"
)


def write_handoff(p_path: Path, node: str, attempt: str, text: str | None = None) -> Path:
    path = dag.handoff_default(p_path.parent, node, attempt)
    path.parent.mkdir(exist_ok=True)
    path.write_text(HANDOFF.format(node=node) if text is None else text, encoding="utf-8")
    return path


def claim(
    p_path: Path, node: str, agent: str = "flash-builder", *, handoff: bool = True
) -> tuple[str, str]:
    """Claim a node the supported way and return (token, attempt id).

    A worker writes its handoff before it delivers, so the helper writes one unless told not to.
    """
    code, text = dag.do_claim(dag.Plan(p_path), node, agent)
    assert code == 0, text
    token = re.search(r"^token: (\S+)$", text, re.M).group(1)
    attempt = re.search(r"^attempt: (\S+)$", text, re.M).group(1)
    if handoff:
        write_handoff(p_path, node, attempt)
    return token, attempt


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
        # The suite may itself run as a plan's verify command, inside the engine. It must then
        # behave exactly as it does on its own, so neither engine flag reaches the tests.
        self._prev_verifying = os.environ.pop("DAG_VERIFYING", None)
        self._prev_snapshot = os.environ.pop("DAG_SNAPSHOT", None)
        dag.clear_plan_cache()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)

    def tearDown(self) -> None:
        os.environ.pop("DAG_VERIFYING", None)
        if self._prev_verifying is not None:
            os.environ["DAG_VERIFYING"] = self._prev_verifying
        if self._prev_snapshot is not None:
            os.environ["DAG_SNAPSHOT"] = self._prev_snapshot
        dag.clear_plan_cache()
        self.tmp.cleanup()

    def test_the_event_written_status_runs_verify_as_a_delivery_does(self) -> None:
        # A verify command that runs engine code behaves differently if the engine's own
        # "taking a snapshot" flag reaches it. This one fails whenever it sees that flag.
        plan_dir = self.base / "self-verify"
        p_path = plan_dir / "plan.yaml"
        node = {**task("Make"), "verify": 'test -z "$DAG_SNAPSHOT" && test -s out.txt'}
        write_yaml(p_path, {"title": "Self verify", "owner": "carlos", "nodes": {"make": node, "ship": task("Ship", ("make",))}})
        out = plan_dir / "out.txt"
        build(p_path, "make", out, "made")

        # Read the file the delivery event wrote. Nothing asks for a refresh.
        written = (plan_dir / "current.md").read_text(encoding="utf-8")
        self.assertIn("1 of 2 nodes are done", written)
        self.assertIn("**Make** (`make`)", written.split("## Delivered")[1])
        self.assertIn("**Ship** (`ship`)", written.split("## Ready to start")[1].split("##")[0])
        self.assertNotIn("does not resolve or its verify fails", written)
        # It says what `status` says: the event-written file and a fresh view agree.
        _, fresh = dag.do_status(dag.Plan(p_path))
        self.assertEqual(written, fresh)
        self.assertNotIn("DAG_SNAPSHOT", dag.verify_env())
        self.assertEqual(dag.verify_env()["DAG_VERIFYING"], "1")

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
        self.assertIn("(round 1 of 3) reported 1 finding(s)", msg)
        self.assertIn("2 round(s) remain before the gate goes to carlos", msg)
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
        self.assertEqual((rec["agent"], rec["model"], rec["tokens"]), ("flash-builder", "gemini-flash", 7))
        # A cost the dispatcher typed is kept, labelled, and is not the measured cost.
        self.assertEqual((rec["costUsd"], rec["typedCostUsd"], rec["costBasis"]), (None, 0.01, "typed by the dispatcher"))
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

        claimed = (plan_dir / "newer.txt").read_text()
        newer = re.search(r"^token: (\S+)$", claimed, re.M).group(1)
        write_handoff(p_path, "slow", re.search(r"^attempt: (\S+)$", claimed, re.M).group(1))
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
        attempt = re.search(r"^attempt: (\S+)$", text, re.M).group(1)
        deliver = {**plan_arg, "id": "step-a", "link": str(self.art_a)}
        self.assertEqual(mcp_server.call("deliver", deliver)[0], 1)
        # Over MCP too, a worker's delivery needs its handoff file.
        code, text = mcp_server.call("deliver", {**deliver, "token": token})
        self.assertEqual(code, 1)
        self.assertIn("a chat reply is not a handoff", text)
        self.assertIn("handoff", tools["deliver"]["inputSchema"]["properties"])
        write_handoff(p_path, "step-a", attempt)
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

    # --- handoffs: a worker's result is a file, not a chat reply --------------

    def test_delivery_needs_a_written_handoff(self) -> None:
        plan_dir = self.base / "handoff-plan"
        p_path = plan_dir / "plan.yaml"
        pick = {"title": "Pick", "kind": "decision", "owner": "carlos", "done_when": "chosen", "after": []}
        write_yaml(p_path, {"title": "Handoff", "owner": "carlos", "nodes": {"pick": pick, "make": task("Make", ("pick",))}})
        out = plan_dir / "out.txt"
        out.write_text("result", encoding="utf-8")

        # The owner's own decision is not a worker's result: it needs no handoff.
        token, _ = claim(p_path, "pick", "carlos", handoff=False)
        self.assertEqual(dag.do_deliver(dag.Plan(p_path), "pick", str(out), "chose", token=token)[0], 0)

        token, attempt = claim(p_path, "make", handoff=False)
        where = dag.handoff_default(plan_dir, "make", attempt)

        def deliver(**kw) -> tuple[int, str]:
            return dag.do_deliver(dag.Plan(p_path), "make", str(out), "built", token=token, **kw)

        # Nothing written: refused, and the claim is still the worker's to finish.
        code, msg = deliver()
        self.assertEqual(code, 1)
        self.assertIn(str(where), msg)
        self.assertIn("a chat reply is not a handoff", msg)
        self.assertEqual(node_events(p_path, "make", "deliver"), [])
        self.assertIn("make", dag.Plan(p_path).claims())

        # The untouched template, a missing section and an empty section are not handoffs.
        write_handoff(p_path, "make", attempt, dag.HANDOFF_TEMPLATE)
        self.assertIn("still holds the template text", deliver()[1])
        write_handoff(p_path, "make", attempt, "## Result\nBuilt it.\n\n## Evidence\nRan it.\n")
        self.assertIn("has no section: Decisions, Open, Next", deliver()[1])
        write_handoff(p_path, "make", attempt, HANDOFF.format(node="make").replace("## Open\nNone.", "## Open\n"))
        self.assertIn("has nothing under: Open", deliver()[1])
        self.assertEqual(node_events(p_path, "make", "deliver"), [])

        # A written handoff delivers, and the delivery names the file and its content.
        write_handoff(p_path, "make", attempt)
        code, msg = deliver()
        self.assertEqual(code, 0, msg)
        (delivery,) = node_events(p_path, "make", "deliver")
        self.assertEqual(delivery["handoff"], f"handoffs/make.{attempt}.md")
        self.assertEqual(delivery["handoff_sha256"], dag.sha256_file(where))
        self.assertEqual(dag.Plan(p_path).node_receipt("make")["handoff"], delivery["handoff"])

        # A question an agent answers is a worker's result too: same rule as a task.
        code, msg = dag.do_add(p_path, "find-out", {"title": "Find out", "kind": "question", "done_when": "answered", "after": ["make"]})
        self.assertEqual(code, 0, msg)
        answer = plan_dir / "answer.md"
        answer.write_text("42", encoding="utf-8")
        q_token, q_attempt = claim(p_path, "find-out", handoff=False)
        code, msg = dag.do_deliver(dag.Plan(p_path), "find-out", str(answer), "answered", token=q_token)
        self.assertEqual(code, 1)
        self.assertIn("a chat reply is not a handoff", msg)
        self.assertEqual(node_events(p_path, "find-out", "deliver"), [])
        self.assertIn("## Hand off", dag.do_brief(dag.Plan(p_path), "find-out")[1])
        write_handoff(p_path, "find-out", q_attempt)
        code, msg = dag.do_deliver(dag.Plan(p_path), "find-out", str(answer), "answered", token=q_token)
        self.assertEqual(code, 0, msg)
        self.assertEqual(node_events(p_path, "find-out", "deliver")[0]["handoff"], f"handoffs/find-out.{q_attempt}.md")
        self.assertEqual(dag.HANDOFF_KINDS, {"task", "question"})

        # The brief told the worker where to write it, and what to write.
        _, brief = dag.do_brief(dag.Plan(p_path), "make")
        self.assertIn("## Hand off", brief)
        for section in dag.HANDOFF_SECTIONS:
            self.assertIn(f"## {section}", brief)
        self.assertNotIn("## Hand off", dag.do_brief(dag.Plan(p_path), "pick")[1])

    def test_work_delivered_before_handoffs_existed_stays_delivered(self) -> None:
        p_path = self.gate_plan()
        self.art_a.write_text("alpha", encoding="utf-8")
        (p_path.parent / "runs.jsonl").write_text(
            json.dumps({"event": "deliver", "node": "step-a", "link": str(self.art_a), "verify_ok": True}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(dag.Plan(p_path).state("step-a"), "done")
        manifest = dag.Plan(p_path).review_manifest("block-gate")
        self.assertNotIn("handoff", manifest["work"][0])

    def test_handoff_is_reviewed_and_a_changed_handoff_is_changed_work(self) -> None:
        p_path = self.built_block()
        manifest = dag.Plan(p_path).review_manifest("block-gate")
        self.assertTrue(all(n["handoff"]["sha256"] for n in manifest["work"]))
        before, _ = dag.work_digests(manifest)

        reviewer = FakeReviewer("findings", (finding("F1", "step-b"),))
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=reviewer)
        self.assertEqual(code, 1, msg)
        self.assertIn("Builder's handoff", reviewer.calls[0]["prompt"])
        self.assertIn("It is not evidence by itself", reviewer.calls[0]["prompt"])

        # The builder answers the finding with evidence in its handoff; the bytes of the
        # deliverable stay as they were. That is changed work, so the next review may run.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-b", "block-gate", "F1")[0], 0)
        token, attempt = claim(p_path, "step-b")
        write_handoff(
            p_path, "step-b", attempt,
            HANDOFF.format(node="step-b").replace("it passed.", "it passed. b.txt:1 handles the edge case."),
        )
        code, msg = dag.do_deliver(dag.Plan(p_path), "step-b", str(self.art_b), "rebuttal", token=token)
        self.assertEqual(code, 0, msg)
        after, _ = dag.work_digests(dag.Plan(p_path).review_manifest("block-gate"))
        self.assertEqual(before["step-a"], after["step-a"])
        self.assertNotEqual(before["step-b"], after["step-b"])
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=FakeReviewer("pass"))
        self.assertEqual(code, 0, msg)

    # --- the owner's seal: the plan may change, the promises may not ----------

    def test_sealed_promises_cannot_be_changed_or_dropped_by_a_run(self) -> None:
        plan_dir = self.base / "sealed-plan"
        p_path = plan_dir / "plan.yaml"
        nodes = {
            "build": {**task("Build"), "implements": ["REQ-A"]},
            "ship": {**task("Ship", ("build",)), "implements": ["REQ-B"]},
        }
        doc = {"title": "Sealed", "owner": "carlos", "seal": "required", "nodes": nodes}
        write_yaml(p_path, doc)
        (plan_dir / "spec.md").write_text("- REQ-A: connectors work\n- REQ-B: it ships\n", encoding="utf-8")
        (plan_dir / "release.md").write_text("# Release\nCarlos: both, in full.\n", encoding="utf-8")
        out = plan_dir / "out.txt"
        out.write_text("x", encoding="utf-8")

        # A plan that requires a seal dispatches nothing before the owner confirms it.
        code, msg = dag.do_claim(dag.Plan(p_path), "build", "flash")
        self.assertEqual(code, 1)
        self.assertIn("waits for carlos's seal", msg)
        self.assertIn("waiting for carlos's seal", "\n".join(dag.Plan(p_path).check()[1]))
        self.assertIn("seal", dashboard.snapshot(p_path) and (plan_dir / "plan.yaml").read_text())
        self.assertNotIn("seal", {t["name"] for t in mcp_server.TOOLS})

        sealed = cli(p_path, "seal", "--note", "both, in full")
        self.assertEqual(sealed.returncode, 0, sealed.stderr)
        self.assertIn("outcome ship", sealed.stdout)
        seal = dag.Plan(p_path).seal()
        self.assertEqual((seal["by"], seal["note"]), ("carlos", "both, in full"))
        self.assertEqual(dag.Plan(p_path).check()[0], [])
        # `check` says so, which is the end condition the planner's brief names.
        self.assertIn("sealed by carlos: 1 outcome(s), 2 requirement(s)", cli(p_path, "check").stdout)
        token = build(p_path, "build", out)
        self.assertTrue(token)

        # The task plan may still grow: work found along the way goes in before the outcome.
        code, msg = dag.do_add(p_path, "harden", {"title": "Harden", "done_when": "hardened", "after": ["build"], "before": ["ship"]})
        self.assertEqual(code, 0, msg)
        self.assertEqual(dag.Plan(p_path).seal_problems(), [])

        # Appending work after the outcome would turn the promise into an intermediate step.
        code, msg = dag.do_add(p_path, "later", {"title": "Later", "done_when": "later", "after": ["ship"]})
        self.assertEqual(code, 1)
        self.assertIn("ship is no longer an outcome", msg)
        self.assertNotIn("later", dag.Plan(p_path).nodes)

        # Narrowing the promise by hand is caught: a criterion, a requirement, a document.
        def edited(change) -> list[str]:
            data = yaml.safe_load(p_path.read_text(encoding="utf-8"))
            change(data)
            write_yaml(p_path, data)
            dag.clear_plan_cache()
            return dag.Plan(p_path).seal_problems()

        original = p_path.read_text(encoding="utf-8")
        self.assertEqual(
            edited(lambda d: d["nodes"]["ship"].update(done_when="a stub ships")),
            ["outcome ship's done condition changed"],
        )
        code, msg = dag.do_claim(dag.Plan(p_path), "harden", "flash")
        self.assertEqual(code, 1)
        self.assertIn("no longer matches what carlos sealed", msg)
        self.assertTrue(any(h.startswith("sealed release:") for h in dag.Plan(p_path).check()[0]))
        p_path.write_text(original, encoding="utf-8")
        self.assertEqual(
            edited(lambda d: d["nodes"]["ship"].update(implements=[])),
            ["outcome ship no longer implements REQ-B"],
        )
        p_path.write_text(original, encoding="utf-8")
        dag.clear_plan_cache()
        (plan_dir / "spec.md").write_text("- REQ-A: connectors work\n", encoding="utf-8")
        self.assertEqual(
            dag.Plan(p_path).seal_problems(),
            ["spec.md changed after it was sealed", "requirement(s) removed: REQ-B"],
        )

        # The owner confirming the change is the only way forward other than restoring it.
        self.assertEqual(edited(lambda d: d["nodes"]["ship"].update(implements=[]))[-1:], ["requirement(s) removed: REQ-B"])
        self.assertEqual(cli(p_path, "seal", "--note", "drop B").returncode, 0)
        dag.clear_plan_cache()
        self.assertEqual(dag.Plan(p_path).seal_problems(), [])
        self.assertEqual(dag.do_claim(dag.Plan(p_path), "harden", "flash")[0], 0)

        # The current view leads with the seal and with what needs the owner.
        view = (plan_dir / "current.md").read_text(encoding="utf-8")
        self.assertIn("carlos sealed this release", view)
        self.assertIn("## Needs carlos", view)
        self.assertIn("## In progress", view)

    def test_unsealed_plans_still_run_and_say_so(self) -> None:
        p_path = self.gate_plan()
        build(p_path, "step-a", self.art_a, "alpha")
        self.assertIn("not sealed: carlos never confirmed", "\n".join(dag.Plan(p_path).check()[1]))

    def test_checks_that_prove_nothing_are_named(self) -> None:
        plan_dir = self.base / "weak-plan"
        p_path = plan_dir / "plan.yaml"
        write_yaml(p_path, {"title": "Weak", "owner": "carlos", "nodes": {
            "none": task("No check"),
            "exists": {**task("Exists", ("none",)), "verify": "test -s out.txt && rg -q done out.txt"},
            "real": {**task("Real", ("exists",)), "verify": "python3 -m unittest discover -s tests"},
        }})
        soft = "\n".join(dag.Plan(p_path).check()[1])
        self.assertIn("none: no verify command", soft)
        self.assertIn("exists: verify only checks that a file or a string exists", soft)
        self.assertNotIn("real:", soft)

    # --- findings left open by the Turn 2.5 review --------------------------

    def test_a_finding_the_next_review_does_not_raise_again_is_closed(self) -> None:
        p_path = self.built_block()
        first = FakeReviewer("findings", (finding("F1", "step-a", "a is wrong"), finding("F2", "step-b", "b is wrong")))
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=first)[0], 1)
        # Reopening step-a cascades to step-b, which builds on it.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "repair")[0], 0)
        build(p_path, "step-a", self.art_a, "alpha repaired")
        build(p_path, "step-b", self.art_b, "beta still wrong")

        # The second review sees both, and raises only the one that is still present.
        second = FakeReviewer("findings", (finding("G1", "step-b", "b is still wrong"),))
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=second)[0], 1)
        open_, resolved = dag.Plan(p_path).findings("block-gate")
        self.assertEqual([f["id"] for f in open_], ["G1"])
        self.assertEqual({f["id"]: f["resolution"] for f in resolved}, {"F1": "not raised again", "F2": "not raised again"})
        # step-a's builder is no longer told to repair a finding nobody holds against it.
        self.assertEqual(dag.Plan(p_path).findings_against("step-a"), [])
        self.assertNotIn("Review findings to repair", dag.do_brief(dag.Plan(p_path), "step-a")[1])
        self.assertIn("b is still wrong", dag.do_brief(dag.Plan(p_path), "step-b")[1])

    def test_a_gate_reopened_from_downstream_learns_why_and_waits_for_changed_work(self) -> None:
        p_path = self.built_block()
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=FakeReviewer("pass"))[0], 0)
        out = p_path.parent / "out.txt"
        build(p_path, "sink-out", out, "v1")
        delivery = dag.Plan(p_path).latest_delivery("sink-out")
        code, msg = dag.do_send_back(dag.Plan(p_path), "sink-out", dag.attempt_of(delivery), "the totals are wrong")
        self.assertEqual(code, 0, msg)

        # The executor reworks under the existing grant: the outcome's claim reopens step-a.
        token, _ = claim(p_path, "sink-out", "dispatcher")
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "sink-out", "carlos: the totals are wrong", token)
        self.assertEqual(code, 0, msg)
        (found,) = dag.Plan(p_path).findings("block-gate")[0]
        self.assertEqual((found["id"], found["node"], found["source"]), ("UP", "step-a", "downstream"))
        self.assertEqual(found["summary"], "carlos: the totals are wrong")
        self.assertIn("the totals are wrong", dag.do_brief(dag.Plan(p_path), "step-a")[1])

        # The same bytes handed in again are not a repair: the gate will not review them.
        build(p_path, "step-a", self.art_a, "alpha")
        build(p_path, "step-b", self.art_b, "beta")
        idle = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=idle)
        self.assertEqual(code, 1)
        self.assertIn("findings whose reviewed work is unchanged", msg)
        self.assertEqual(idle.calls, [])

        # Changed work is reviewed, and the reviewer is told the owner's reason.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "repair the totals")[0], 0)
        build(p_path, "step-a", self.art_a, "alpha with right totals")
        build(p_path, "step-b", self.art_b, "beta")
        reviewer = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=reviewer)
        self.assertEqual(code, 0, msg)
        self.assertIn("carlos: the totals are wrong", reviewer.calls[0]["prompt"])
        self.assertEqual(dag.Plan(p_path).findings("block-gate"), ([], []))

    # --- review converges: rounds are capped, and only important findings hold a gate ---

    def test_review_rounds_are_capped_and_the_gate_then_goes_to_the_owner(self) -> None:
        p_path = self.built_block()
        view = p_path.parent / "current.md"

        def round_of_findings(fid: str) -> tuple[str, FakeReviewer]:
            reviewer = FakeReviewer("findings", (finding(fid, "step-a", f"{fid} is wrong"),))
            code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=reviewer)
            self.assertEqual(code, 1, msg)
            return msg, reviewer

        def repair(content: str) -> None:
            self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "repair")[0], 0)
            build(p_path, "step-a", self.art_a, content)
            build(p_path, "step-b", self.art_b, "beta")

        msg, first = round_of_findings("F1")
        self.assertIn("(round 1 of 3)", msg)
        # The dispatcher is told the round. The first reviewer is not: its prompt is the one the
        # evaluation scored best, with nothing about rounds in it.
        self.assertNotIn("## Round", first.calls[0]["prompt"])
        repair("alpha v2")

        # From the second round the reviewer is told which files changed, and to judge those.
        msg, second = round_of_findings("G1")
        prompt = second.calls[0]["prompt"]
        self.assertIn("## Round 2 of 3", prompt)
        changed = prompt.split("Files that changed since the last review:")[1].split("## What to decide")[0]
        self.assertIn(f"- {self.art_a}", changed)
        self.assertNotIn(f"- {self.art_b}\n", changed)
        self.assertIn("1 round(s) remain before the gate goes to carlos", msg)
        self.assertNotIn("last round before the gate goes", prompt)
        # Later rounds, where a loop of repairs is the risk, ask for the class and no repeats.
        self.assertIn("Do not repeat a finding that is repaired. Report a defect as its class", prompt)
        self.assertNotIn("Report a defect as its class", first.calls[0]["prompt"])
        repair("alpha v3")

        msg, third = round_of_findings("H1")
        self.assertIn("last round before the gate goes to carlos", third.calls[0]["prompt"])
        self.assertIn("That was the last of 3 round(s)", msg)
        self.assertEqual(node_events(p_path, "block-gate", "review")[-1]["round"], 3)
        repair("alpha v4")

        # The work changed again, and still no fourth review is launched: the limit is reached.
        idle = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=idle)
        self.assertEqual(code, 1)
        self.assertIn("has had 3 review round(s), its limit of 3", msg)
        self.assertIn("allow-reviews block-gate --rounds N", msg)
        self.assertEqual(idle.calls, [])
        plan = dag.Plan(p_path)
        self.assertTrue(plan.at_review_limit("block-gate"))
        self.assertEqual(plan.review_rounds("block-gate"), (3, 3))

        # It is the owner's turn, in the file the engine writes and on the dashboard.
        dag.do_status(dag.Plan(p_path))
        needs = view.read_text(encoding="utf-8").split("## Needs carlos")[1].split("## Open review findings")[0]
        self.assertIn("Decide on **Block Gate** (`block-gate`). It has had 3 review round(s), its limit of 3", needs)
        self.assertIn("allow-reviews block-gate --rounds 1", needs)
        gate = next(n for n in dashboard.snapshot(p_path)["nodes"] if n["id"] == "block-gate")
        self.assertTrue(gate["your_turn"] and gate["at_review_limit"])
        # The dispatch list and the Portal view say the same: it waits on the owner.
        self.assertIn("review limit reached with 1 open finding(s): carlos decides", dag.do_ready(dag.Plan(p_path))[1])
        out = self.base / "limit-artifact.json"
        self.assertEqual(portal_export.do_export_artifact(dag.Plan(p_path), slug=None, output=out)[0], 0)
        exported = json.loads(out.read_text(encoding="utf-8"))["data"]
        self.assertTrue(next(n for n in exported["nodes"] if n["id"] == "block-gate")["yourTurn"])
        self.assertEqual((exported["summary"]["yourTurnNodes"], exported["summary"]["readyNodes"]), (1, 0))
        # Allowing more rounds is the owner's alone: it is not an MCP tool, and it needs a reason.
        self.assertFalse({"allow_reviews", "allow-reviews"} & {t["name"] for t in mcp_server.TOOLS})
        self.assertNotEqual(cli(p_path, "allow-reviews", "block-gate", "--rounds", "1").returncode, 0)
        allowed = cli(p_path, "allow-reviews", "block-gate", "--rounds", "1", "--note", "one more, the change is risky")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn("may now have 4 review round(s); 3 used", allowed.stdout)
        (extension,) = node_events(p_path, "block-gate", "review_extension")
        self.assertEqual((extension["by"], extension["note"]), ("carlos", "one more, the change is risky"))

        final = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=final)
        self.assertEqual(code, 0, msg)
        self.assertIn("## Round 4 of 4", final.calls[0]["prompt"])
        # A pass starts the count again, at the plan's own limit.
        self.assertEqual(dag.Plan(p_path).review_rounds("block-gate"), (0, 3))

        data = yaml.safe_load(p_path.read_text(encoding="utf-8"))
        data["review_rounds"] = 5
        write_yaml(p_path, data)
        dag.clear_plan_cache()
        self.assertEqual(dag.Plan(p_path).review_cap("block-gate"), 5)
        data["nodes"]["block-gate"]["review_rounds"] = 1
        write_yaml(p_path, data)
        dag.clear_plan_cache()
        self.assertEqual(dag.Plan(p_path).review_cap("block-gate"), 1)

    def test_every_finding_holds_the_gate_whatever_its_tag(self) -> None:
        p_path = self.built_block()

        def sev(fid: str, severity: str, node: str | None = "step-a") -> dict:
            return {**finding(fid, node, f"{fid} {severity}"), "severity": severity}

        # A reviewer cannot pass a gate by calling a defect small. A nit and a pre-existing
        # defect hold the gate exactly as an important finding does, until each is answered.
        minor = FakeReviewer("findings", (sev("N1", "nit"), sev("P1", "pre-existing", None)))
        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=minor)
        self.assertEqual(code, 1, msg)
        self.assertIn("reported 2 finding(s); the gate stays open", msg)
        self.assertIn("#N1 [nit] on step-a", msg)
        self.assertIn("#P1 [pre-existing] on the block", msg)
        self.assertIn("Every finding holds the gate until it is answered, whatever its tag", msg)
        self.assertEqual(dag.Plan(p_path).state("block-gate"), "ready")
        self.assertEqual(node_events(p_path, "block-gate", "deliver"), [])
        open_ = dag.Plan(p_path).findings("block-gate")[0]
        self.assertEqual({f["id"]: f["severity"] for f in open_}, {"N1": "nit", "P1": "pre-existing"})

        # The tag is a label for whoever answers: it is shown, and it tells the reviewer what to
        # leave out. It is never a way through.
        # The first round's prompt asks for no tag: wording about tags, rounds and classes scored
        # lower on known defects there. A reviewer may still give one, and it is kept.
        prompt = minor.calls[0]["prompt"]
        for text in ("severity", "## Round", "Report a defect as its class"):
            self.assertNotIn(text, prompt)
        dag.do_status(dag.Plan(p_path))
        listed = (p_path.parent / "current.md").read_text(encoding="utf-8").split("## Open review findings")[1]
        self.assertIn("#N1` [nit] on step-a", listed)
        self.assertIn("#P1` [pre-existing] on the whole block", listed)

        # Answering: the nit is repaired; the owner closes the pre-existing one with a reason.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "N1")[0], 0)
        build(p_path, "step-a", self.art_a, "alpha repaired")
        build(p_path, "step-b", self.art_b, "beta")
        evidence = p_path.parent / "tracked.md"
        evidence.write_text("tracked as its own node", encoding="utf-8")
        code, msg = dag.do_resolve_finding(dag.Plan(p_path), "block-gate", "P1", "invalid", str(evidence), "not this block's doing; tracked")
        self.assertEqual(code, 0, msg)
        second = FakeReviewer("pass")
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=second)[0], 0)
        # From the second round the reviewer is asked for the tag and told what it means.
        for text in ("Every finding holds the gate until it is answered, whatever its label",
                     "`important`", "`nit`", "`pre-existing`", '"severity": "important | nit | pre-existing"'):
            self.assertIn(text, second.calls[0]["prompt"])

        # A pass that carries a finding, of any tag, says two things at once: no verdict.
        parsed, why = dag.parse_verdict(verdict_text("# Gate review `r-1`", "pass", (sev("N9", "nit"),)), "r-1", ["step-a"])
        self.assertIsNone(parsed)
        self.assertIn("a pass verdict cannot carry findings", why)
        # A severity the engine does not know is not a verdict.
        parsed, why = dag.parse_verdict(verdict_text("# Gate review `r-1`", "findings", (sev("X1", "catastrophic"),)), "r-1", ["step-a"])
        self.assertIsNone(parsed)
        self.assertIn("severity 'catastrophic'", why)
        # A finding with no severity is important, as every finding was before the tag existed.
        parsed, _ = dag.parse_verdict(verdict_text("# Gate review `r-1`", "findings", (finding("F9", "step-a"),)), "r-1", ["step-a"])
        self.assertEqual((parsed["verdict"], parsed["findings"][0]["severity"]), ("findings", "important"))

    # --- defects a second-family reviewer found in the evaluation cases -------

    def test_reordering_declared_files_is_not_changed_work(self) -> None:
        p_path = self.gate_plan()
        data = yaml.safe_load(p_path.read_text(encoding="utf-8"))
        data["nodes"]["step-a"]["files"] = ["a.txt", "extra.txt"]
        write_yaml(p_path, data)
        (p_path.parent / "extra.txt").write_text("extra", encoding="utf-8")
        build(p_path, "step-a", self.art_a, "alpha")
        build(p_path, "step-b", self.art_b, "beta")
        before, _ = dag.work_digests(dag.Plan(p_path).review_manifest("block-gate"))
        data["nodes"]["step-a"]["files"] = ["extra.txt", "a.txt"]
        write_yaml(p_path, data)
        dag.clear_plan_cache()
        after, _ = dag.work_digests(dag.Plan(p_path).review_manifest("block-gate"))
        self.assertEqual(before, after)

    def test_a_tree_identity_covers_linked_and_unreadable_folders(self) -> None:
        tree = self.base / "tree"
        (tree / "real").mkdir(parents=True)
        (tree / "real" / "f.txt").write_text("x", encoding="utf-8")
        one, two = self.base / "one", self.base / "two"
        one.mkdir()
        two.mkdir()
        (tree / "linked").symlink_to(one)
        first = dag.fingerprint(str(tree), self.base)
        self.assertTrue(first["sha256"])
        # Repointing a linked folder is a change, though nothing inside the tree's own files moved.
        (tree / "linked").unlink()
        (tree / "linked").symlink_to(two)
        self.assertNotEqual(dag.fingerprint(str(tree), self.base)["sha256"], first["sha256"])
        # A folder that cannot be read leaves the whole tree without an identity.
        locked = tree / "locked"
        locked.mkdir()
        (locked / "g.txt").write_text("y", encoding="utf-8")
        locked.chmod(0)
        try:
            got = dag.fingerprint(str(tree), self.base)
            if os.geteuid() != 0:
                self.assertIsNone(got["sha256"])
                self.assertIn("unreadable folder", got["unpinned"])
        finally:
            locked.chmod(0o755)

    def test_owner_send_back_of_a_gate_outcome_reaches_above_an_earlier_gate(self) -> None:
        plan_dir = self.base / "two-gates"
        p_path = plan_dir / "plan.yaml"
        gate = {"kind": "gate", "done_when": "the block holds"}
        write_yaml(p_path, {"title": "Two gates", "owner": "carlos", "nodes": {
            "base": {**task("Base"), "files": ["base.txt"]},
            "gate-one": {**gate, "title": "Gate one", "after": ["base"]},
            "top": {**task("Top", ("gate-one",)), "files": ["top.txt"]},
            "gate-out": {**gate, "title": "Outcome gate", "after": ["top"]},
        }})
        base, top = plan_dir / "base.txt", plan_dir / "top.txt"
        build(p_path, "base", base, "base v1")
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "gate-one", launcher=FakeReviewer("pass"))[0], 0)
        build(p_path, "top", top, "top v1")
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "gate-out", launcher=FakeReviewer("pass"))[0], 0)
        shown = dag.attempt_of(dag.Plan(p_path).latest_delivery("gate-out"))
        code, msg = dag.do_send_back(dag.Plan(p_path), "gate-out", shown, "the base figures are wrong")
        self.assertEqual(code, 0, msg)

        # The defect is above gate-one. The owner's verdict on the outcome reaches it.
        code, msg = dag.do_pushback(dag.Plan(p_path), "base", "gate-out", "carlos: the base figures are wrong")
        self.assertEqual(code, 0, msg)
        self.assertIn("cascaded to: gate-one, top", msg)
        self.assertEqual(dag.Plan(p_path).findings("gate-one")[0][0]["id"], "UP")

        # Handing in the same bytes everywhere repairs nothing, and no review runs.
        build(p_path, "base", base, "base v1")
        idle = FakeReviewer("pass")
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "gate-one", launcher=idle)[0], 1)
        self.assertEqual(idle.calls, [])

        # The repair is upstream only. Both gates review, though "top" is byte-identical.
        self.assertEqual(dag.do_pushback(dag.Plan(p_path), "base", "gate-one", "repair the figures")[0], 0)
        build(p_path, "base", base, "base v2, figures corrected")
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "gate-one", launcher=FakeReviewer("pass"))[0], 0)
        build(p_path, "top", top, "top v1")
        final = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(p_path), "gate-out", launcher=final)
        self.assertEqual(code, 0, msg)
        self.assertIn("the base figures are wrong", final.calls[0]["prompt"])
        self.assertEqual(dag.Plan(p_path).state("gate-out"), "review")

    def test_a_delegated_acceptance_says_who_ran_it(self) -> None:
        p_path = self.built_block()
        self.assertEqual(dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=FakeReviewer("pass"))[0], 0)
        build(p_path, "sink-out", p_path.parent / "out.txt", "v1")
        attempt = dag.attempt_of(dag.Plan(p_path).latest_delivery("sink-out"))
        done = cli(p_path, "accept", "sink-out", "--attempt", attempt, "--note", "your call", "--agent", "reconciler")
        self.assertEqual(done.returncode, 0, done.stderr)
        (accepted,) = node_events(p_path, "sink-out", "accept")
        self.assertEqual((accepted["by"], accepted["note"], accepted["run_by"]), ("carlos", "your call", "reconciler"))

    # --- measured usage: read from the session's own record ------------------

    def test_usage_is_measured_from_the_session_record(self) -> None:
        import usage

        def line(mid: str, model: str, out: int, **more) -> str:
            use = {"input_tokens": 2, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 10,
                   "output_tokens": out, "output_tokens_details": {"thinking_tokens": 3}}
            return json.dumps({"type": "assistant", "sessionId": "s-1", "agentId": "a-1", "effort": "high",
                               "timestamp": more.get("ts", "2026-01-01T00:00:00Z"),
                               "message": {"id": mid, "model": model, "usage": use}})

        claude = self.base / "agent-a-1.jsonl"
        # One response is written once per content block: the same message id must count once.
        claude.write_text("\n".join([
            line("m1", "claude-fable-5-2", 20),
            line("m1", "claude-fable-5-2", 20),
            line("m2", "claude-fable-5-2", 30, ts="2026-01-01T00:00:05Z"),
            '{"type": "assistant", "torn',
        ]) + "\n", encoding="utf-8")
        got = usage.measure(str(claude))
        self.assertEqual((got["usage_source"], got["harness"], got["model"]), ("transcript", "claude-code", "claude-fable-5-2"))
        self.assertEqual((got["requests"], got["output_tokens"], got["input_tokens"]), (2, 50, 4))
        self.assertEqual((got["cache_read_input_tokens"], got["reasoning_tokens"], got["wall_ms"]), (200, 6, 5000))
        self.assertEqual(got["cost_basis"], "not-stated")
        self.assertNotIn("cost_usd", got)

        codex = self.base / "rollout-x.jsonl"
        total = {"input_tokens": 1000, "cached_input_tokens": 900, "cache_write_input_tokens": 0,
                 "output_tokens": 40, "reasoning_output_tokens": 15}
        codex.write_text("\n".join(json.dumps(x) for x in [
            {"type": "session_meta", "timestamp": "2026-01-01T00:00:00Z", "payload": {"id": "c-1"}},
            {"type": "turn_context", "payload": {"model": "gpt-6-astra", "effort": "high"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {**total, "output_tokens": 10}}}},
            {"type": "event_msg", "timestamp": "2026-01-01T00:01:00Z",
             "payload": {"type": "token_count", "info": {"total_token_usage": total}, "rate_limits": {"plan_type": "pro"}}},
        ]) + "\n", encoding="utf-8")
        got = usage.measure(str(codex))
        # Codex counts cached input inside input_tokens; the totals are running, so the last wins.
        self.assertEqual((got["harness"], got["model"], got["input_tokens"], got["cache_read_input_tokens"]), ("codex", "gpt-6-astra", 100, 900))
        self.assertEqual((got["output_tokens"], got["reasoning_tokens"], got["billing"]), (40, 15, "subscription:pro"))

        receipt = self.base / "receipt.json"
        receipt.write_text(json.dumps({"launcher": {"model": "claude-fable-5-2", "effort": "max"},
                                       "terminal": {**GOOD_META, "wall_ms": 7}}), encoding="utf-8")
        got = usage.measure(str(receipt))
        self.assertEqual((got["usage_source"], got["cost_usd"], got["cost_basis"]), ("receipt", 0.25, "sdk-list-price"))
        self.assertEqual((got["model"], got["effort"], got["output_tokens"]), ("claude-fable-5-2", "max", 20))

        # A receipt that states its own basis keeps it: a subscription estimate read as a
        # worker's session record is still an estimate, and is not counted as a charge.
        estimate = self.base / "estimate.json"
        estimate.write_text(json.dumps({"usage": {"input_tokens": 1, "output_tokens": 2}, "total_cost_usd": 0.7,
                                        "cost_basis": "list-price-estimate-on-subscription"}), encoding="utf-8")
        got = usage.measure(str(estimate))
        self.assertEqual((got["cost_usd"], got["cost_basis"]), (0.7, "list-price-estimate-on-subscription"))
        nested = self.base / "review-receipt.json"
        nested.write_text(json.dumps({"terminal": {**GOOD_META, "cost_basis": "list-price-estimate-on-subscription"}}), encoding="utf-8")
        self.assertEqual(usage.measure(str(nested))["cost_basis"], "list-price-estimate-on-subscription")
        cost = dag.delivery_cost({"session": got})
        self.assertEqual((cost["costUsd"], cost["charged"]), (0.7, False))
        self.assertTrue(dag.delivery_cost({"session": usage.measure(str(receipt))})["charged"])

        # Unknown stays unknown: it is not zero, and it never stops a delivery.
        self.assertEqual(usage.measure("no-such-session-anywhere")["usage_source"], "unknown")
        empty = self.base / "empty.jsonl"
        empty.write_text("{}\n", encoding="utf-8")
        self.assertEqual(usage.measure(str(empty))["usage_source"], "unknown")

        p_path = self.gate_plan()
        token, _ = claim(p_path, "step-a")
        self.art_a.write_text("alpha", encoding="utf-8")
        code, msg = dag.do_deliver(
            dag.Plan(p_path), "step-a", str(self.art_a), "built", token=token,
            session=str(claude), tokens=999, effort="high",
        )
        self.assertEqual(code, 0, msg)
        (delivery,) = node_events(p_path, "step-a", "deliver")
        self.assertEqual((delivery["session"]["output_tokens"], delivery["harness"], delivery["model"]), (50, "claude-code", "claude-fable-5-2"))
        # What the dispatcher typed is kept beside the measurement, not in place of it.
        self.assertEqual((delivery["tokens"], delivery["effort"]), (999, "high"))
        token, _ = claim(p_path, "step-b")
        self.art_b.write_text("beta", encoding="utf-8")
        code, msg = dag.do_deliver(dag.Plan(p_path), "step-b", str(self.art_b), "built", token=token, session="gone")
        self.assertEqual(code, 0, msg)
        self.assertEqual(node_events(p_path, "step-b", "deliver")[0]["session"]["usage_source"], "unknown")

    # --- guards hold at the moment of delivery, not only before verification ---

    def test_handoff_and_seal_are_rechecked_when_the_delivery_is_recorded(self) -> None:
        plan_dir = self.base / "late-change"
        p_path = plan_dir / "plan.yaml"
        out = plan_dir / "out.txt"
        node = {**task("Make"), "implements": ["REQ-A"]}
        write_yaml(p_path, {"title": "Late", "owner": "carlos", "nodes": {"make": dict(node)}})
        (plan_dir / "spec.md").write_text("- REQ-A: it works\n", encoding="utf-8")
        out.write_text("x", encoding="utf-8")
        self.assertEqual(cli(p_path, "seal").returncode, 0)

        # The verify command empties the handoff while it runs: the delivery is refused.
        token, attempt = claim(p_path, "make")
        handoff = dag.handoff_default(plan_dir, "make", attempt)
        node["verify"] = f": > {shlex.quote(str(handoff))}"
        write_yaml(p_path, {"title": "Late", "owner": "carlos", "nodes": {"make": dict(node)}})
        code, msg = dag.do_deliver(dag.Plan(p_path), "make", str(out), "built", token=token)
        self.assertEqual(code, 1)
        self.assertIn("it changed while make was being verified", msg)
        self.assertEqual(node_events(p_path, "make", "deliver"), [])

        # The verify command edits a sealed document while it runs: the delivery is refused.
        write_handoff(p_path, "make", attempt)
        node["verify"] = "echo '- REQ-B: more' >> spec.md"
        write_yaml(p_path, {"title": "Late", "owner": "carlos", "nodes": {"make": dict(node)}})
        code, msg = dag.do_deliver(dag.Plan(p_path), "make", str(out), "built", token=token)
        self.assertEqual(code, 1)
        self.assertIn("no longer matches what carlos sealed", msg)
        self.assertEqual(node_events(p_path, "make", "deliver"), [])

    def test_a_review_goes_stale_when_a_sealed_document_changes_under_it(self) -> None:
        p_path = self.gate_plan()
        (p_path.parent / "release.md").write_text("# Release\nAll of it.\n", encoding="utf-8")
        build(p_path, "step-a", self.art_a, "alpha")
        build(p_path, "step-b", self.art_b, "beta")
        self.assertEqual(cli(p_path, "seal").returncode, 0)
        self.assertIn("release.md", dag.Plan(p_path).review_manifest("block-gate")["documents"])

        def edit() -> None:
            (p_path.parent / "release.md").write_text("# Release\nHalf of it.\n", encoding="utf-8")

        code, msg = dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=FakeReviewer("pass", during=edit))
        self.assertEqual(code, 1)
        self.assertIn("is stale", msg)
        self.assertEqual(node_events(p_path, "block-gate", "deliver"), [])

    # --- the current view follows every kind of event --------------------------

    def test_current_view_follows_claims_findings_and_verdicts(self) -> None:
        p_path = self.gate_plan()
        view = p_path.parent / "current.md"

        def text() -> str:
            # Read as the owner would: nothing here asks the engine to refresh the file, so
            # every assertion below holds only if the event itself wrote it.
            return view.read_text(encoding="utf-8")

        self.assertFalse(view.exists())
        _, attempt = claim(p_path, "step-a", "worker-1")
        self.assertIn(f"attempt `{attempt}` by worker-1", text().split("## In progress")[1])
        dag.do_release(dag.Plan(p_path), "step-a", "retry", attempt=attempt)
        self.assertIn("- **Step A** (`step-a`)", text().split("## Ready to start")[1])
        self.assertIn("Nothing is claimed.", text())
        session = self.base / "receipt.json"
        session.write_text(json.dumps({"model": "m-1", "usage": {"input_tokens": 1, "output_tokens": 2}, "total_cost_usd": 0.4}), encoding="utf-8")
        token, _ = claim(p_path, "step-a")
        self.art_a.write_text("alpha", encoding="utf-8")
        dag.do_deliver(dag.Plan(p_path), "step-a", str(self.art_a), "built", token=token, session=str(session), cost_usd=99.0)
        build(p_path, "step-b", self.art_b, "beta", cost_usd=3.0)
        delivered = text()
        self.assertIn("## Delivered", delivered)
        self.assertIn("Handoff: ", delivered)
        self.assertIn("a gate: run `review-gate`", delivered)
        # The measured cost is shown, with its basis; a typed one is shown only when nothing
        # was measured, and is labelled as typed.
        self.assertIn("$0.40 measured (sdk-list-price)", delivered)
        self.assertNotIn("$99.00", delivered)
        self.assertIn("$3.00 typed by the dispatcher", delivered)
        dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=FakeReviewer("findings", (finding("F1", "step-a", "a is wrong"),)))
        self.assertIn("a is wrong", text().split("## Open review findings")[1])

        # A pushback and its cascade write the file themselves. It is read straight after them,
        # before any other event, so removing that write would fail here.
        code, msg = dag.do_pushback(dag.Plan(p_path), "step-a", "block-gate", "F1")
        self.assertEqual(code, 0, msg)
        self.assertIn("cascaded to: step-b", msg)
        reopened = text()
        self.assertIn("- **Step A** (`step-a`)", reopened.split("## Ready to start")[1].split("##")[0])
        self.assertIn("**Step B** (`step-b`) waits on: step-a", reopened.split("## Waiting on other work")[1])
        self.assertNotIn("## Delivered", reopened)
        build(p_path, "step-a", self.art_a, "alpha fixed", session=str(session), cost_usd=99.0)
        build(p_path, "step-b", self.art_b, "beta", cost_usd=3.0)
        # The passing review ran on a subscription: its $0.25 is a list-price estimate, and
        # nothing was charged.
        on_subscription = FakeReviewer(raw=lambda kw: run_result(
            verdict_text(kw["prompt"], "pass"), cost_basis="list-price-estimate-on-subscription"))
        dag.do_review_gate(dag.Plan(p_path), "block-gate", launcher=on_subscription)
        self.assertNotIn("## Open review findings", text())
        self.assertIn("$0.25 from the review receipt (list-price-estimate-on-subscription)", text())
        build(p_path, "sink-out", p_path.parent / "out.txt", "v1")
        waiting = text().split("## Needs carlos")[1].split("## In progress")[0]
        self.assertIn("Accept or send back **", waiting)
        self.assertIn("accept sink-out --attempt", waiting)
        shown = dag.attempt_of(dag.Plan(p_path).latest_delivery("sink-out"))
        dag.do_accept(dag.Plan(p_path), "sink-out", shown)
        self.assertIn("Nothing needs carlos right now.", text())

        # The Portal view keeps three kinds of figure apart. Its total holds what a record states
        # for metered work: step A's $0.40. The review's $0.25 is a subscription estimate, where
        # nothing was charged. The $3 typed for step B has its own field, and the $99 typed
        # beside step A's measurement is in none of them.
        out = self.base / "artifact.json"
        code, msg = portal_export.do_export_artifact(dag.Plan(p_path), slug=None, output=out)
        self.assertEqual(code, 0, msg)
        data = json.loads(out.read_text(encoding="utf-8"))["data"]
        self.assertEqual(data["summary"]["totalCostUsd"], 0.4)
        self.assertEqual(data["summary"]["subscriptionEstimateUsd"], 0.25)
        self.assertEqual(data["summary"]["dispatcherTypedCostUsd"], 3.0)
        receipts = {n["id"]: n["receipt"] for n in data["nodes"]}
        self.assertEqual((receipts["step-a"]["costUsd"], receipts["step-a"]["costBasis"]), (0.4, "measured (sdk-list-price)"))
        self.assertEqual((receipts["step-b"]["costUsd"], receipts["step-b"]["typedCostUsd"]), (None, 3.0))
        gate = receipts["block-gate"]
        self.assertEqual((gate["costBasis"], gate["charged"]), ("from the review receipt (list-price-estimate-on-subscription)", False))
        # The gate's own delivery carries the basis, so no view has to guess it.
        self.assertEqual(node_events(p_path, "block-gate", "deliver")[-1]["cost_basis"], "list-price-estimate-on-subscription")


class TestMeasurement(unittest.TestCase):
    """telemetry.py, evals.py and the subscription launchers. Nothing here reaches a network or
    launches a model: transports and CLIs are replaced."""

    def setUp(self) -> None:
        dag.clear_plan_cache()
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.plan_dir = self.base / "measured"
        self.p_path = self.plan_dir / "plan.yaml"
        gate = {"title": "Secret client gate", "kind": "gate", "done_when": "ok", "after": ["build"]}
        write_yaml(self.p_path, {"title": "Secret client plan", "owner": "carlos", "nodes": {
            "build": {"title": "Secret client title", "kind": "task", "done_when": "secret criterion",
                      "verify": "test -s out.txt", "after": []},
            "gate": gate,
            "ship": {"title": "Ship", "kind": "task", "done_when": "shipped", "after": ["gate"]},
        }})
        (self.plan_dir / "out.txt").write_text("x", encoding="utf-8")
        # Set directly, not through mock: the tests call mock.patch.stopall between phases.
        self._prev_env = {k: os.environ.get(k) for k in ("LANGFUSE_BASE_URL", "DAG_VERIFYING", "DAG_SNAPSHOT")}
        os.environ["LANGFUSE_BASE_URL"] = "https://lf.test"
        os.environ.pop("DAG_VERIFYING", None)
        os.environ.pop("DAG_SNAPSHOT", None)

    def tearDown(self) -> None:
        mock.patch.stopall()
        for key, value in self._prev_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        dag.clear_plan_cache()
        self.tmp.cleanup()

    def log(self, *events: dict) -> None:
        with open(self.plan_dir / "runs.jsonl", "a", encoding="utf-8") as handle:
            for i, event in enumerate(events):
                handle.write(json.dumps({"at": f"2026-01-01T00:00:{i:02d}+00:00", **event}) + "\n")
        dag.clear_plan_cache()

    def scripted_run(self) -> None:
        session = {"usage_source": "transcript", "harness": "claude-code", "model": "m-worker",
                   "input_tokens": 5, "output_tokens": 7, "cost_usd": 0.5, "cost_basis": "sdk-list-price"}
        self.log(
            {"event": "claim", "node": "build", "attempt": "a1", "agent": "w"},
            {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True,
             "verify_ms": 10, "handoff": "handoffs/build.a1.md", "session": session, "cost_usd": 99.0},
            # A first review is replaced; its late verdict arrives after the second one passed.
            {"event": "claim", "node": "gate", "attempt": "r1", "agent": "rev", "review": "rev-1"},
            {"event": "release", "node": "gate", "attempt": "r1", "via": "attempt"},
            {"event": "claim", "node": "gate", "attempt": "r2", "agent": "rev", "review": "rev-2"},
            {"event": "review", "node": "gate", "attempt": "r2", "review": "rev-2", "outcome": "pass",
             "findings": [], "model": "m-review", "harness": "codex", "cost_usd": None,
             "usage": {"input_tokens": 3, "output_tokens": 4}},
            {"event": "deliver", "node": "gate", "attempt": "r2", "review": "rev-2", "link": "r.json", "verify_ok": True},
            {"event": "review", "node": "gate", "attempt": "r1", "review": "rev-1", "outcome": "stale", "findings": []},
            {"event": "claim", "node": "ship", "attempt": "s1", "agent": "w"},
            {"event": "deliver", "node": "ship", "attempt": "s1", "link": "out.txt", "verify_ok": True, "cost_usd": 2.0},
            # The outcome's claim reopens "build"; the cascade through the gate names no attempt.
            {"event": "pushback", "node": "build", "by": "ship", "reason": "secret reason", "delivery_attempt": "a1"},
            {"event": "pushback", "node": "gate", "by": "ship", "cascade_from": "build", "reason": "cascade"},
        )

    def projected(self) -> dict:
        return telemetry.project(dag.Plan(self.p_path))

    def test_projection_attributes_each_judgment_to_the_attempt_it_names(self) -> None:
        self.scripted_run()
        got = self.projected()
        self.assertEqual(
            sorted((t["node"], t["attempt"], t["outcome"]) for t in got["traces"].values()),
            [("build", "a1", "delivered"), ("gate", "r1", "released"), ("gate", "r1", "review-stale"),
             ("gate", "r2", "review-pass"), ("ship", "s1", "delivered")],
        )

        def scores(node: str, attempt: str, outcome: str | None = None) -> dict:
            tids = {
                tid for tid, t in got["traces"].items()
                if (t["node"], t["attempt"]) == (node, attempt) and outcome in (None, t["outcome"])
            }
            return {s["name"]: s["value"] for s in got["scores"] if s["traceId"] in tids}

        # The late, stale review is a judgment of its own attempt, not of the one that passed.
        # That attempt's trace was already complete when it was released, so the verdict is a
        # trace of its own: a trace that has been sent never changes.
        self.assertEqual(scores("gate", "r1", "review-stale"), {"dag_review_verdict": "stale", "dag_review_findings": 0})
        self.assertEqual(scores("gate", "r1", "released"), {})
        self.assertEqual(scores("gate", "r2")["dag_review_verdict"], "pass")
        # Both reopenings are attributed: the named one, and the cascade that names no attempt.
        self.assertEqual(scores("build", "a1"), {"dag_verify": 1, "dag_handoff": 1, "dag_reopened": 1})
        self.assertEqual(scores("gate", "r2")["dag_reopened"], 1)
        self.assertEqual(scores("ship", "s1"), {"dag_handoff": 0})

    def test_the_owner_verdict_and_the_review_round_are_judgments_too(self) -> None:
        self.log(
            {"event": "claim", "node": "build", "attempt": "a1", "agent": "w"},
            {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True},
            {"event": "claim", "node": "gate", "attempt": "r1", "agent": "rev", "review": "rev-1"},
            {"event": "review", "node": "gate", "attempt": "r1", "review": "rev-1", "outcome": "findings",
             "findings": [{"id": "F1"}], "round": 1},
            {"event": "release", "node": "gate", "attempt": "r1", "via": "review"},
            {"event": "claim", "node": "gate", "attempt": "r2", "agent": "rev", "review": "rev-2"},
            {"event": "review", "node": "gate", "attempt": "r2", "review": "rev-2", "outcome": "pass", "findings": [], "round": 2},
            {"event": "deliver", "node": "gate", "attempt": "r2", "review": "rev-2", "link": "r.json", "verify_ok": True},
            # The owner sends the first delivery of the outcome back, then accepts the second.
            {"event": "claim", "node": "ship", "attempt": "s1", "agent": "w"},
            {"event": "deliver", "node": "ship", "attempt": "s1", "link": "out.txt", "verify_ok": True},
            {"event": "pushback", "node": "ship", "by": "carlos", "via": "send-back", "send_back": "sb-1",
             "delivery_attempt": "s1", "reason": "secret words"},
            {"event": "claim", "node": "ship", "attempt": "s2", "agent": "w"},
            {"event": "deliver", "node": "ship", "attempt": "s2", "link": "out.txt", "verify_ok": True},
            {"event": "accept", "node": "ship", "by": "carlos", "delivery_attempt": "s2"},
        )
        got = self.projected()

        def scores(node: str, attempt: str) -> dict:
            tid = telemetry.trace_id("measured", node, attempt)
            return {s["name"]: s["value"] for s in got["scores"] if s["traceId"] == tid}

        self.assertEqual(scores("ship", "s1"), {"dag_handoff": 0, "dag_owner_verdict": "sent-back", "dag_reopened": 1})
        self.assertEqual(scores("ship", "s2"), {"dag_handoff": 0, "dag_owner_verdict": "accepted"})
        # Which round each review was, so rounds-to-pass can be read for the gate.
        self.assertEqual(scores("gate", "r1"), {"dag_review_verdict": "findings", "dag_review_findings": 1, "dag_review_round": 1})
        self.assertEqual(scores("gate", "r2")["dag_review_round"], 2)
        self.assertNotIn("secret words", json.dumps(got))
        # They are sent, once, like every other judgment.
        self.exporting()
        telemetry.export(self.p_path)
        sent = {(s["name"], s["value"]) for s in self.scores_sent}
        self.assertTrue({("dag_owner_verdict", "sent-back"), ("dag_owner_verdict", "accepted"), ("dag_review_round", 2)} <= sent)
        self.assertEqual(telemetry.export(self.p_path)["scores_new"], 0)

    def test_projection_prefers_measured_cost_and_sends_no_plan_text(self) -> None:
        self.scripted_run()
        got = self.projected()

        def generation(node: str, attempt: str) -> dict:
            spans = got["traces"][telemetry.trace_id("measured", node, attempt)]["spans"]
            span = next(s for s in spans if s["name"] in {"worker-session", "review-session"})
            return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}

        build_gen = generation("build", "a1")
        # The session stated $0.50; the dispatcher typed $99. The measurement is what is sent.
        self.assertEqual(json.loads(build_gen["langfuse.observation.cost_details"]), {"total": 0.5})
        self.assertEqual(build_gen["langfuse.observation.metadata.costBasis"], "sdk-list-price")
        self.assertEqual(json.loads(build_gen["langfuse.observation.usage_details"]), {"input": 5, "output": 7, "total": 12})
        # A typed figure with nothing measured behind it is sent, and labelled as typed.
        root = got["traces"][telemetry.trace_id("measured", "ship", "s1")]["spans"][0]
        meta = {a["key"]: next(iter(a["value"].values())) for a in root["attributes"]}
        self.assertEqual(meta["langfuse.observation.metadata.costBasis"], "dispatcher-reported")
        # A subscription review states no cost: none is sent, and it is unknown, not zero.
        review_gen = generation("gate", "r2")
        self.assertNotIn("langfuse.observation.cost_details", review_gen)
        self.assertEqual(review_gen["langfuse.observation.metadata.costStatus"], "unknown")
        blob = json.dumps(got)
        for private in ("Secret client", "secret criterion", "secret reason"):
            self.assertNotIn(private, blob)

    def exporting(self, send=None):
        sent: list[str] = []

        def fake_trace(creds, spans):
            sent.append(spans[0]["traceId"])
            return send(spans) if send else (True, False, "200")

        self.scores_sent: list[dict] = []

        def fake_scores(creds, scores):
            self.scores_sent.extend(scores)
            return True, "202"

        patches = [
            mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")),
            mock.patch.object(telemetry, "_send_trace", side_effect=fake_trace),
            mock.patch.object(telemetry, "send_scores", side_effect=fake_scores),
        ]
        for p in patches:
            p.start()
        return sent

    def test_export_sends_each_trace_once_and_holds_what_it_cannot_confirm(self) -> None:
        self.scripted_run()
        sent = self.exporting()
        first = telemetry.export(self.p_path)
        self.assertEqual((first["sent_traces"], first["errors"]), (5, []))
        # Every judgment the log holds went out with the traces, each exactly once.
        expected = telemetry.project(dag.Plan(self.p_path))["scores"]
        self.assertEqual((first["scores_new"], first["sent_scores"]), (len(expected), len(expected)))
        self.assertEqual(sorted(s["id"] for s in self.scores_sent), sorted(s["id"] for s in expected))
        self.assertEqual(len({s["id"] for s in self.scores_sent}), len(self.scores_sent))
        self.assertEqual(
            sorted({s["name"] for s in self.scores_sent}),
            ["dag_handoff", "dag_reopened", "dag_review_findings", "dag_review_verdict", "dag_verify"],
        )
        again = telemetry.export(self.p_path)
        self.assertEqual((again["traces_new"], again["sent_traces"], len(sent)), (0, 0, 5))
        self.assertEqual((again["scores_new"], again["sent_scores"], len(self.scores_sent)), (0, 0, len(expected)))
        mock.patch.stopall()

        # A judgment recorded later is sent on the next export, alone.
        self.log({"event": "claim", "node": "build", "attempt": "a9", "agent": "w"},
                 {"event": "release", "node": "build", "attempt": "a9", "via": "token"})
        self.exporting()
        later = telemetry.export(self.p_path)
        self.assertEqual((later["sent_traces"], later["sent_scores"], self.scores_sent), (1, 0, []))
        mock.patch.stopall()
        # A refused score batch is not recorded as sent, and goes out next time.
        self.log({"event": "claim", "node": "build", "attempt": "a8", "agent": "w"},
                 {"event": "deliver", "node": "build", "attempt": "a8", "link": "out.txt", "verify_ok": True})
        with mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")), \
                mock.patch.object(telemetry, "_send_trace", return_value=(True, False, "200")), \
                mock.patch.object(telemetry, "send_scores", return_value=(False, "500: down")):
            refused = telemetry.export(self.p_path)
        self.assertEqual((refused["sent_scores"], len(refused["errors"])), (0, 1))
        self.exporting()
        retried = telemetry.export(self.p_path)
        self.assertEqual((retried["sent_traces"], retried["sent_scores"]), (0, 2))
        self.assertEqual(sorted(s["name"] for s in self.scores_sent), ["dag_handoff", "dag_verify"])
        mock.patch.stopall()

        # A send that timed out may have arrived: it is held, reported, and not sent again.
        self.log({"event": "claim", "node": "build", "attempt": "a2", "agent": "w"},
                 {"event": "deliver", "node": "build", "attempt": "a2", "link": "out.txt", "verify_ok": True})
        sent = self.exporting(lambda spans: (False, False, "None: TimeoutError"))
        held = telemetry.export(self.p_path)
        self.assertEqual((held["sent_traces"], held["unconfirmed"]), (0, ["build.a2"]))
        retry = telemetry.export(self.p_path)
        self.assertEqual((retry["traces_new"], retry["unconfirmed"], len(sent)), (0, ["build.a2"], 1))
        self.assertTrue(retry["errors"])
        mock.patch.stopall()
        sent = self.exporting()
        self.assertEqual(telemetry.export(self.p_path, resend_unconfirmed=True)["sent_traces"], 1)
        mock.patch.stopall()

        # A send that was certainly refused is tried again by the next export.
        self.log({"event": "claim", "node": "build", "attempt": "a3", "agent": "w"},
                 {"event": "deliver", "node": "build", "attempt": "a3", "link": "out.txt", "verify_ok": True})
        self.exporting(lambda spans: (False, True, "500: down"))
        self.assertEqual(telemetry.export(self.p_path)["unconfirmed"], [])
        mock.patch.stopall()
        self.exporting()
        self.assertEqual(telemetry.export(self.p_path)["sent_traces"], 1)
        mock.patch.stopall()

        # The ledger is per Langfuse instance: another host has received nothing yet.
        with mock.patch.dict(os.environ, {"LANGFUSE_BASE_URL": "https://other.test"}):
            self.assertEqual(telemetry.export(self.p_path, dry_run=True)["traces_new"], 9)
        self.assertTrue(telemetry._not_delivered(None, "URLError: [Errno -5] No address associated with hostname"))
        self.assertFalse(telemetry._not_delivered(None, "TimeoutError: timed out"))

    def test_a_verdict_that_arrives_after_its_attempt_was_exported_is_still_sent(self) -> None:
        self.log({"event": "claim", "node": "build", "attempt": "a1", "agent": "w"},
                 {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True},
                 {"event": "claim", "node": "gate", "attempt": "r1", "agent": "rev", "review": "rev-1"},
                 {"event": "release", "node": "gate", "attempt": "r1", "via": "attempt"})
        sent = self.exporting()
        self.assertEqual(telemetry.export(self.p_path)["sent_traces"], 2)
        released = dict(telemetry.project(dag.Plan(self.p_path))["traces"])

        # The released review finishes late. Its verdict, usage and cost still reach Langfuse,
        # as a new trace; the trace already sent for that attempt is left exactly as it was.
        self.log({"event": "review", "node": "gate", "attempt": "r1", "review": "rev-1", "outcome": "stale",
                  "findings": [], "model": "m-review", "cost_usd": 1.0, "usage": {"input_tokens": 3, "output_tokens": 4}})
        after = telemetry.project(dag.Plan(self.p_path))["traces"]
        for tid, trace in released.items():
            self.assertEqual(after[tid], trace)
        late = telemetry.export(self.p_path)
        self.assertEqual((late["traces_new"], late["sent_traces"], len(sent)), (1, 1, 3))
        (new,) = [t for tid, t in after.items() if tid not in released]
        self.assertEqual((new["node"], new["attempt"], new["outcome"]), ("gate", "r1", "review-stale"))
        self.assertIn("review-session", [s["name"] for s in new["spans"]])
        self.assertEqual(telemetry.export(self.p_path)["traces_new"], 0)

    def test_readback_fails_on_unexported_attempts_and_on_wrong_values(self) -> None:
        self.scripted_run()
        with mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")), \
                mock.patch.object(telemetry, "READ_PAUSE_S", 0):
            # Nothing was ever exported: that is a failure to report, not a clean result.
            empty = telemetry.readback(self.p_path)
            self.assertEqual(len(empty["unexported"]), 5)
            self.assertEqual(empty["traces"], [])

            self.exporting()
            telemetry.export(self.p_path)
            mock.patch.stopall()
            got = telemetry.project(dag.Plan(self.p_path))

            def answer(wrong: bool):
                def fake(creds, method, path, body=None, headers=None):
                    tid = re.search(r"traceId=([0-9a-f]+)", path).group(1)
                    if "/observations" in path:
                        rows = [{"id": s["spanId"], "type": "SPAN"} for s in got["traces"][tid]["spans"]]
                        return 200, {"data": rows}
                    rows = [
                        {"name": s["name"], "dataType": s["dataType"],
                         **({"stringValue": s["value"]} if s["dataType"] == "CATEGORICAL" else {"value": s["value"]})}
                        for s in got["scores"] if s["traceId"] == tid
                    ]
                    if wrong:
                        rows = [{**r, "value": 0} if r["name"] == "dag_verify" else r for r in rows]
                    return 200, {"data": rows}
                return fake

            with mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")), \
                    mock.patch.object(telemetry, "request", side_effect=answer(False)):
                clean = telemetry.readback(self.p_path)
            self.assertEqual((clean["unexported"], clean["missing"], len(clean["traces"])), ([], [], 5))
            # The right number of scores with a different value is a mismatch.
            with mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")), \
                    mock.patch.object(telemetry, "request", side_effect=answer(True)):
                self.assertEqual(telemetry.readback(self.p_path)["missing"], ["build.a1"])

    def test_eval_scoring_matches_one_finding_to_one_defect(self) -> None:
        case = {"id": "c", "expect": {"verdict": "findings", "findings": [
            {"id": "send-back", "any_of": ["send[- ]?back", "reject"]},
            {"id": "dashboard", "any_of": ["dashboard"]},
        ]}}

        def verdict(*summaries: str) -> dict:
            items = [{"id": f"F{i}", "summary": s, "evidence": "e", "criterion": "c"} for i, s in enumerate(summaries, 1)]
            return {"verdict": "findings" if items else "pass", "findings": items, "not_established": []}

        both = evals.score_verdict(case, verdict("no send-back path", "the dashboard is stale", "something else"), None)
        self.assertEqual((both["eval_verdict_correct"], both["eval_findings_recalled"], both["eval_unexpected"]), (1, 1.0, 1))
        # One finding that mentions both is counted for one defect only.
        one = evals.score_verdict(case, verdict("the dashboard shows a rejected command"), None)
        self.assertEqual((one["eval_findings_recalled"], one["eval_unexpected"]), (0.5, 0))
        self.assertEqual(one["detail"]["recalled"], {"send-back": "F1", "dashboard": None})
        missed = evals.score_verdict(case, verdict(), None)
        self.assertEqual((missed["eval_completed"], missed["eval_verdict_correct"], missed["eval_findings_recalled"]), (1, 0, 0.0))
        failed = evals.score_verdict(case, None, "timed out")
        self.assertEqual((failed["eval_completed"], failed["eval_verdict_correct"], failed["eval_unexpected"]), (0, 0, None))

    def test_eval_replays_the_original_prompt_against_a_checked_fixture(self) -> None:
        fixture = self.base / "fixture"
        fixture.mkdir()
        (fixture / "f.txt").write_text("frozen", encoding="utf-8")
        receipt = self.base / "receipt.json"
        receipt.write_text(json.dumps({
            "review": "review-old-1", "prompt": "# Gate review `review-old-1`\nRead /live/work/f.txt",
            "inputs": {"work": [{"node": "build"}]},
        }), encoding="utf-8")
        cases = self.base / "cases.yaml"
        digest = dag.fingerprint(str(fixture), self.base)["sha256"]
        write_yaml(cases, {"dataset": "d", "cases": [{
            "id": "c1", "receipt": "receipt.json", "cwd": "fixture", "add_dirs": ["fixture"],
            "prompt": "recorded",
            "rewrite": [{"from": "/live/work", "to": "fixture", "to_path": True}],
            "fixtures": [{"path": "fixture", "sha256_prefix": digest[:12]}],
            "expect": {"verdict": "pass", "findings": []},
        }]})
        doc = evals.load_cases(cases)
        case = doc["cases"][0]
        prompt, _, reviewable = evals.case_prompt(case, "eval-c1-x")
        self.assertEqual(prompt, f"# Gate review `eval-c1-x`\nRead {fixture}/f.txt")
        self.assertEqual(reviewable, ["build"])
        self.assertEqual(evals.fixture_problems(case), [])

        # A run is scored from the launcher's result and kept on disk; nothing is launched here.
        out = self.base / "results" / "run-a"
        out.mkdir(parents=True)
        def reply(**kwargs):
            return run_result(verdict_text(kwargs["prompt"], "pass"), total_cost_usd=1.5)

        config = {"harness": "claude-code", "model": "m", "effort": "high", "max_turns": 1, "max_budget_usd": 1.0, "timeout_s": 1.0}
        with mock.patch.object(council, "launch_review", side_effect=reply) as launch:
            result = evals.run_case(case, config, out)
        self.assertEqual(launch.call_args.kwargs["harness"], "claude-code")
        self.assertEqual(launch.call_args.kwargs["cwd"], str(fixture))
        self.assertEqual((result["scores"]["eval_verdict_correct"], result["measures"]["cost_usd"]), (1, 1.5))
        evals.summarize("run-a", doc, config, [result], out)
        table = evals.compare(self.base / "results")
        self.assertIn("| run-a | claude-code | m | high | 1/1 | 1/1 | n/a | 0 | $1.50 |", table)

        # A run on Codex asks for a placeholder model. The launcher reads the model that ran,
        # and that is the one the result, the summary, the comparison and Langfuse carry.
        def codex_reply(**kwargs):
            return run_result(verdict_text(kwargs["prompt"], "pass"), model="gpt-6-astra", total_cost_usd=None)

        asked = {**config, "harness": "codex", "model": "codex-default"}
        out_b = self.base / "results" / "run-b"
        out_b.mkdir()
        with mock.patch.object(council, "launch_review", side_effect=codex_reply):
            on_codex = evals.run_case(case, asked, out_b)
        self.assertEqual((on_codex["config"]["model"], on_codex["config"]["requested_model"]), ("gpt-6-astra", "codex-default"))
        summary = evals.summarize("run-b", doc, asked, [on_codex], out_b)
        self.assertEqual(summary["config"]["model"], "gpt-6-astra")
        self.assertIn("| run-b | codex | gpt-6-astra | high |", evals.compare(self.base / "results"))
        sent: list[dict] = []
        with mock.patch.object(telemetry, "credentials", return_value=("https://lf.test", "pk", "sk")), \
                mock.patch.object(telemetry, "request", return_value=(200, {"id": "x"})), \
                mock.patch.object(telemetry, "send_spans", side_effect=lambda creds, spans: sent.extend(spans) or (True, "200")), \
                mock.patch.object(telemetry, "send_scores", return_value=(True, "202")):
            evals.to_langfuse("run-b", doc, [on_codex])
        attrs = {a["key"]: next(iter(a["value"].values())) for s in sent for a in s["attributes"]}
        self.assertEqual(attrs["langfuse.observation.model.name"], "gpt-6-astra")
        self.assertIn({"stringValue": "model:gpt-6-astra"}, attrs["langfuse.trace.tags"]["values"])
        # A stored run that still names the placeholder is corrected when it is scored again.
        stale = {**on_codex, "config": asked}
        (out_b / "c1.json").write_text(json.dumps(stale), encoding="utf-8")
        (out_b / "summary.json").write_text(json.dumps({"label": "run-b", "config": asked}), encoding="utf-8")
        with mock.patch.object(evals, "to_langfuse", return_value={}):
            rescored = {s["label"]: s for s in evals.rescore(doc, self.base / "results")}
        self.assertEqual(rescored["run-b"]["config"]["model"], "gpt-6-astra")

        # Changed bytes are not the case any more: it is skipped, not replayed.
        (fixture / "f.txt").write_text("edited", encoding="utf-8")
        with mock.patch.object(council, "launch_review") as launch:
            skipped = evals.run_case(case, config, out)
        launch.assert_not_called()
        self.assertIn("expected", skipped["skipped"])

    def test_subscription_launchers_confine_the_reviewer_and_read_its_result(self) -> None:
        calls: list[dict] = []

        def cli_returning(stdout: str, code: int = 0, timed_out: bool = False):
            def fake(argv, *, stdin, cwd, timeout_s, env):
                calls.append({"argv": argv, "stdin": stdin, "env": env})
                for i, arg in enumerate(argv):
                    if arg == "-o":
                        Path(argv[i + 1]).write_text("the verdict", encoding="utf-8")
                return {"stdout": stdout, "stderr": "boom", "code": code, "wall_ms": 9, "timed_out": timed_out}
            return fake

        common = dict(prompt="P", system_prompt="S", model="claude-fable-5-2", effort="max",
                      max_turns=5, max_budget_usd=2.0, timeout_s=3.0, cwd=str(self.base), add_dirs=[str(self.base)])
        result = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "the verdict",
                             "session_id": "s-1", "num_turns": 4, "total_cost_usd": 1.25,
                             "usage": {"input_tokens": 1, "output_tokens": 2}})
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"}), \
                mock.patch.object(council, "_run_cli", side_effect=cli_returning(result)):
            run = council.launch_review(harness="claude-code", **common)
        argv = calls[-1]["argv"]
        # Read-only tools, none of the dispatcher's setup, and the signed-in plan, not an API key.
        for flag in ("--safe-mode", "--restricted", "--strict-mcp-config"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(self.base))
        self.assertEqual(calls[-1]["stdin"], "P")
        self.assertNotIn("ANTHROPIC_API_KEY", calls[-1]["env"])
        self.assertIsNone(council.terminal_failure(run))
        self.assertEqual((run["text"], run["harness"], run["meta"]["total_cost_usd"]), ("the verdict", "claude-code", 1.25))
        self.assertEqual(run["meta"]["cost_basis"], "list-price-estimate-on-subscription")

        with mock.patch.object(council, "_run_cli", side_effect=cli_returning("not json", code=1)):
            self.assertIn("without a JSON result", council.terminal_failure(council.launch_review(harness="claude-code", **common)))
        with mock.patch.object(council, "_run_cli", side_effect=cli_returning("", timed_out=True)):
            self.assertEqual(council.terminal_failure(council.launch_review(harness="claude-code", **common)), "the reviewer timed out")

        events = "\n".join(json.dumps(e) for e in [
            {"type": "thread.started", "thread_id": "t-1"},
            {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 8}},
        ])
        with mock.patch.object(council, "_run_cli", side_effect=cli_returning(events)):
            run = council.launch_review(harness="codex", **common)
        argv = calls[-1]["argv"]
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        # A Claude model id means "Codex's own model"; `max` is Codex's highest level.
        self.assertNotIn("-m", argv)
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertEqual(calls[-1]["stdin"], "S\n\nP")
        self.assertIsNone(council.terminal_failure(run))
        self.assertEqual((run["text"], run["meta"]["session_id"], run["meta"]["total_cost_usd"]), ("the verdict", "t-1", None))
        self.assertEqual((run["meta"]["usage"]["input_tokens"], run["meta"]["usage"]["cache_read_input_tokens"]), (40, 60))
        with mock.patch.object(council, "_run_cli", side_effect=cli_returning(events)):
            council.launch_review(harness="codex", **{**common, "model": "codex-default"})
        self.assertNotIn("-m", calls[-1]["argv"])
        with mock.patch.object(council, "_run_cli", side_effect=cli_returning('{"type": "error", "message": "no"}', code=1)):
            self.assertIn("codex exited 1", council.terminal_failure(council.launch_review(harness="codex", **common)))

    def test_review_gate_passes_the_harness_through_and_refuses_an_unknown_one(self) -> None:
        write_handoff(self.p_path, "build", "a1")
        self.log({"event": "claim", "node": "build", "attempt": "a1", "agent": "w", "token_sha256": "x"},
                 {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True,
                  "handoff": "handoffs/build.a1.md"})
        data = yaml.safe_load(self.p_path.read_text(encoding="utf-8"))
        data["nodes"]["build"]["files"] = ["out.txt"]
        write_yaml(self.p_path, data)
        dag.clear_plan_cache()
        code, msg = dag.do_review_gate(dag.Plan(self.p_path), "gate", harness="carrier-pigeon", launcher=FakeReviewer("pass"))
        self.assertEqual(code, 1)
        self.assertIn("--harness must be one of claude-code, codex, agent-sdk", msg)
        reviewer = FakeReviewer("pass")
        code, msg = dag.do_review_gate(dag.Plan(self.p_path), "gate", harness="codex", launcher=reviewer)
        self.assertEqual(code, 0, msg)
        self.assertEqual(reviewer.calls[0]["harness"], "codex")
        # Each reviewer is told what it can actually do. On Codex that is a read-only sandbox
        # with a shell, not three file tools.
        told = reviewer.calls[0]["system_prompt"]
        self.assertIn("read-only sandbox", told)
        self.assertNotIn("Read, Grep, Glob", told)
        self.assertIn("Your tools are read-only (Read, Grep, Glob)", dag.review_system_prompt("claude-code"))
        (event,) = [e for e in dag.Plan(self.p_path).history("gate") if e.get("event") == "review"]
        # This launcher named no model, so the placeholder asked for is all there is to record.
        self.assertEqual((event["harness"], event["model"], event["cost_basis"]), ("codex", "codex-default", "sdk-list-price"))

    def test_an_evaluation_reviews_with_the_engines_current_prompt(self) -> None:
        # A real receipt: the engine reviews a block and records what the reviewer was given.
        write_handoff(self.p_path, "build", "a1")
        self.log({"event": "claim", "node": "build", "attempt": "a1", "agent": "w", "token_sha256": "x"},
                 {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True,
                  "handoff": "handoffs/build.a1.md"})
        data = yaml.safe_load(self.p_path.read_text(encoding="utf-8"))
        data["nodes"]["build"]["files"] = ["out.txt"]
        write_yaml(self.p_path, data)
        dag.clear_plan_cache()
        found = FakeReviewer("findings", (finding("F1", "build", "the output is wrong"),))
        dag.do_review_gate(dag.Plan(self.p_path), "gate", launcher=found)
        receipt = next(e for e in dag.Plan(self.p_path).history("gate") if e.get("event") == "review")["receipt"]

        fixture = self.base / "frozen"
        cases = self.base / "cases.yaml"
        write_yaml(cases, {"dataset": "d", "cases": [
            {"id": "first", "receipt": receipt, "cwd": "frozen",
             "rewrite": [{"from": str(self.plan_dir), "to": "frozen", "to_path": True}],
             "expect": {"verdict": "findings", "findings": []}},
            {"id": "second", "receipt": receipt, "earlier_findings": receipt, "cwd": "frozen",
             "rewrite": [{"from": str(self.plan_dir), "to": "frozen", "to_path": True}],
             "expect": {"verdict": "pass", "findings": []}},
        ]})
        first, second = evals.load_cases(cases)["cases"]

        # The prompt is built now, by the engine, from the recorded inputs: it carries today's
        # rules, and points at the fixture, not at the live folder.
        prompt, _, reviewable = evals.case_prompt(first, "eval-first-1")
        self.assertEqual(reviewable, ["build"])
        self.assertEqual(prompt, dag.build_review_prompt(
            mock.Mock(path=fixture / "plan.yaml", owner="the owner"), "gate",
            json.loads(json.dumps(json.loads(Path(receipt).read_text())["inputs"]).replace(str(self.plan_dir), str(fixture))),
            "eval-first-1", [], [], round_no=1, round_cap=dag.REVIEW_ROUND_CAP, changed=[],
        ))
        for text in ("# Gate review `eval-first-1`", "## What to decide", f"{fixture}/out.txt"):
            self.assertIn(text, prompt)
        # A first review is told nothing about rounds, tags or classes: that wording scored
        # lower on known defects, so it is kept for later rounds.
        for text in ("## Round", "severity", "Report a defect as its class"):
            self.assertNotIn(text, prompt)
        self.assertNotIn(str(self.plan_dir), prompt)
        # A case that stands for a later round shows the findings that were open then.
        later, _, _ = evals.case_prompt(second, "eval-second-1")
        self.assertIn("## Round 2 of 3", later)
        self.assertIn("Give each finding a `severity`", later)
        self.assertIn("## Earlier findings on this gate", later)
        self.assertIn("the output is wrong", later)
        # The recorded text can still be replayed, to compare against the past.
        recorded, _, _ = evals.case_prompt({**first, "prompt": "recorded"}, "eval-first-2")
        self.assertIn("# Gate review `eval-first-2`", recorded)
        self.assertIn(f"{fixture}/out.txt", recorded)

    def test_a_review_is_recorded_under_the_model_that_ran(self) -> None:
        write_handoff(self.p_path, "build", "a1")
        self.log({"event": "claim", "node": "build", "attempt": "a1", "agent": "w", "token_sha256": "x"},
                 {"event": "deliver", "node": "build", "attempt": "a1", "link": "out.txt", "verify_ok": True,
                  "handoff": "handoffs/build.a1.md"})
        data = yaml.safe_load(self.p_path.read_text(encoding="utf-8"))
        data["nodes"]["build"]["files"] = ["out.txt"]
        write_yaml(self.p_path, data)
        dag.clear_plan_cache()
        # Codex picks its own model. The launcher reads which one from the session's record.
        measured = FakeReviewer(raw=lambda kw: run_result(
            verdict_text(kw["prompt"], "pass"), model="gpt-6-astra", total_cost_usd=None, cost_basis="subscription"))
        code, msg = dag.do_review_gate(dag.Plan(self.p_path), "gate", harness="codex", launcher=measured)
        self.assertEqual(code, 0, msg)
        history = dag.Plan(self.p_path).history("gate")
        (review,) = [e for e in history if e.get("event") == "review"]
        (delivery,) = [e for e in history if e.get("event") == "deliver"]
        self.assertEqual((review["model"], review["requested_model"]), ("gpt-6-astra", "codex-default"))
        self.assertEqual((delivery["model"], delivery["harness"]), ("gpt-6-astra", "codex"))
        receipt = json.loads(Path(review["receipt"]).read_text(encoding="utf-8"))
        self.assertEqual((receipt["launcher"]["model"], receipt["terminal"]["model"]), ("gpt-6-astra", "gpt-6-astra"))
        # Langfuse sees the model that ran, not the placeholder.
        got = telemetry.project(dag.Plan(self.p_path))
        trace = next(t for t in got["traces"].values() if t["node"] == "gate")
        tags = next(a for a in trace["spans"][0]["attributes"] if a["key"] == "langfuse.trace.tags")
        self.assertIn({"stringValue": "model:gpt-6-astra"}, tags["value"]["arrayValue"]["values"])
        # The name that was asked for travels beside it.
        asked = next(a for a in trace["spans"][0]["attributes"] if a["key"] == "langfuse.observation.metadata.requestedModel")
        self.assertEqual(asked["value"], {"stringValue": "codex-default"})
        self.assertEqual(dag.REVIEW_DEFAULTS["harness"], "claude-code")
        self.assertGreaterEqual(dag.REVIEW_DEFAULTS["max_budget_usd"], 8.0)


if __name__ == "__main__":
    unittest.main()
