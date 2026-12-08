#!/usr/bin/env python3
"""Offline tests for the action queue (queueing.py) and tickets (tickets.py).

No robot: SK.run_skill / status are replaced with fakes. Run:
    python -m unittest tests.test_queue_and_tickets -v
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import queueing
import tickets
import skills as SK

FAKE_SKILLS = {
    "say_hint": {"motion": False, "params": {"properties": {"text": {"type": "string"}}}},
    "point_at": {"motion": True, "ticket_required": True,
                 "params": {"properties": {"joint": {"type": "string"}},
                            "required": ["joint"]}},
}
CALLS = []          # [(skill, args, lease)]
BLOCK = {}          # skill -> threading.Event to release the call


def fake_validate(skill, args):
    spec = FAKE_SKILLS.get(skill)
    if not spec:
        return None, "unknown skill %r" % skill
    if spec.get("params", {}).get("required") and skill == "point_at" \
            and "joint" not in (args or {}):
        return None, "missing required argument 'joint'"
    return dict(spec, name=skill), None


def fake_preflight(spec):
    return {"estop": False, "lease": {"held": False, "generation": 1},
            "arms": []}, None


def fake_run_skill(name, args, out_dir, lease=None, planned_end=None):
    CALLS.append((name, args, lease, planned_end))
    ev = BLOCK.get(name)
    if ev:
        ev.wait(5)
    return {"ok": args.get("fail") is not True,
            "skill": name, "planned_end": planned_end}


def fake_acquire():
    return "LEASE-1", None


ACQUIRED = []


def fake_release(lease):
    ACQUIRED.append(("release", lease))


class QueueTest(unittest.TestCase):
    def setUp(self):
        CALLS.clear()
        BLOCK.clear()
        ACQUIRED.clear()
        self._orig = SK.run_skill
        SK.run_skill = fake_run_skill
        self.tmp = tempfile.mkdtemp(prefix="kq_")
        bridge = types.SimpleNamespace(validate=fake_validate,
                                       preflight=fake_preflight,
                                       RUNS=self.tmp)
        self.q = queueing.ActionQueue(bridge, acquire=fake_acquire,
                                      release=fake_release)

    def tearDown(self):
        SK.run_skill = self._orig
        # drain: a worker thread may still be executing queued actions from
        # this test; wait until the queue is idle so the next test starts
        # from a clean CALLS list
        for ev in list(BLOCK.values()):
            ev.set()
        t0 = time.time()
        while time.time() - t0 < 5:
            s = self.q.status()
            if not s["queued"] and not s["running"] and not s["aux"]:
                break
            time.sleep(0.02)
        CALLS.clear()

    def _wait_reports(self, n, timeout=5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            reps = self.q.status()["reports"]
            if len(reps) >= n:
                return reps
            time.sleep(0.02)
        self.fail("only %d reports after %.1fs" % (len(self.q.status()["reports"]), timeout))

    def test_invalid_action_rejected_at_enqueue(self):
        out, err = self.q.enqueue("ep1", [{"skill": "nope"}])
        self.assertIsNone(out)
        self.assertIn("unknown skill", err)
        out, err = self.q.enqueue("ep1", [{"skill": "point_at", "args": {}}])
        self.assertIsNone(out)
        self.assertIn("missing required", err)

    def test_fifo_order_and_reports(self):
        out, err = self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "a"}},
            {"skill": "say_hint", "args": {"text": "b"}},
        ])
        self.assertIsNone(err)
        reps = self._wait_reports(2)
        self.assertEqual([r["status"] for r in reps], ["done", "done"])
        self.assertEqual([r["skill"] for r in reps], ["say_hint", "say_hint"])
        # reports persisted on disk
        p = os.path.join(self.tmp, "ep1", "actions.jsonl")
        self.assertTrue(os.path.exists(p))
        lines = [json.loads(l) for l in open(p, encoding="utf-8")]
        self.assertEqual(len(lines), 2)

    def test_depth_limit(self):
        BLOCK["say_hint"] = threading.Event()
        self.q.enqueue("ep1", [{"skill": "say_hint", "args": {"text": "1"}}])
        out, err = self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": str(i)}} for i in range(3)])
        self.assertIsNone(out)
        self.assertIn("depth", err)
        BLOCK["say_hint"].set()

    def test_error_drops_rest(self):
        BLOCK["say_hint"] = threading.Event()
        self.q.enqueue("ep1", [{"skill": "say_hint", "args": {"text": "slow"}}])
        time.sleep(0.1)
        self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "x", "fail": True}},
            {"skill": "say_hint", "args": {"text": "y"}},
        ])
        BLOCK["say_hint"].set()
        reps = self._wait_reports(2)
        self.assertEqual(reps[0]["status"], "done")
        self.assertEqual(reps[1]["status"], "error")
        self.assertEqual(reps[1].get("queue_dropped"), 1)
        self.assertEqual(self.q.status()["queued"], [])

    def test_motion_acquires_lease(self):
        self.q.enqueue("ep1", [{"skill": "point_at", "args": {"joint": "left_knee"}}])
        reps = self._wait_reports(1)
        self.assertEqual(reps[0]["status"], "done")
        self.assertEqual(CALLS[0][2], "LEASE-1")          # lease passed through
        self.assertEqual(ACQUIRED, [("release", "LEASE-1")])

    def test_planned_end_declared(self):
        ends = {"left": {"q_deg": [1, 2, 3, 4, 5, 6]}}
        out, _ = self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "a"}, "ends": ends}])
        self.assertEqual(self.q.planned_end()["ends"], ends)
        self._wait_reports(1)

    def test_planned_end_forwarded_to_skill(self):
        ends = {"left": {"q_deg": [0, 0, 0, 0, 0, 0]}}
        self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "a"}, "ends": ends}])
        self._wait_reports(1)
        self.assertEqual(CALLS[0][3]["ends"], ends)

    def test_stale_when_preflight_fails_at_start(self):
        def bad_preflight(spec):
            return None, "E-STOP active"
        self.q.bridge.preflight = bad_preflight
        self.q.enqueue("ep1", [{"skill": "say_hint", "args": {"text": "a"}}])
        reps = self._wait_reports(1)
        self.assertEqual(reps[0]["status"], "stale")
        self.assertEqual(CALLS, [])   # never executed

    def test_replace_from_atomic(self):
        out, _ = self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "a"}},
            {"skill": "say_hint", "args": {"text": "b"}},
        ])
        aid = out["queued"][1]["action_id"]
        out2, err = self.q.enqueue("ep1", [
            {"skill": "say_hint", "args": {"text": "c"}}], replace_from=aid)
        self.assertIsNone(err)
        self.assertEqual(out2["dropped"], [aid])
        self.assertEqual(out2["queue_depth"], 2)


class TicketTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tk_")
        tickets.TICKET_DIR = self.dir

    def test_issue_consume_once(self):
        t = tickets.issue("point_at", ttl=60, by="tester")
        ok, why = tickets.consume(t["ticket"], "point_at")
        self.assertTrue(ok, why)
        ok, why = tickets.consume(t["ticket"], "point_at")
        self.assertFalse(ok)
        self.assertIn("consumed", why)

    def test_skill_mismatch(self):
        t = tickets.issue("point_at", ttl=60)
        ok, why = tickets.consume(t["ticket"], "set_gripper")
        self.assertFalse(ok)
        self.assertIn("mismatch", why)

    def test_expiry(self):
        t = tickets.issue("point_at", ttl=-1)
        ok, why = tickets.consume(t["ticket"], "point_at")
        self.assertFalse(ok)
        self.assertIn("expired", why)

    def test_unknown(self):
        ok, why = tickets.consume("T-NOPE-000", "point_at")
        self.assertFalse(ok)
        self.assertIn("unknown", why)


if __name__ == "__main__":
    unittest.main()
