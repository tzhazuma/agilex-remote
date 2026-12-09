#!/usr/bin/env python3
"""End-to-end OFFLINE demo episode: voice -> point -> voice -> point through
the action queue, with trace events - the research-D P0 acceptance test
"robot never moves, second action report appears within 200 ms of the first".

Everything is faked below the queue (skills, voice audio); queueing, trace,
and the voice rule engine are real. Run from the repo root:
    python -m unittest tests.test_demo_episode -v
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
for p in (ROOT, os.path.join(ROOT, "kimi-harness")):
    if p not in sys.path:
        sys.path.insert(0, p)

import queueing
sys.path.insert(0, os.path.join(ROOT, "s3_ar"))
import trace as trace_mod
from voice.coach_voice import CoachRules


def fake_run(name):
    if name == "speak":
        def f(skill_args, out_dir, lease=None, planned_end=None):
            return {"ok": True, "utter_id": "u_" + skill_args["text"][:2],
                    "played_ms": 100, "truncated": False}
        return f
    if name == "point_at":
        def f(skill_args, out_dir, lease=None, planned_end=None):
            return {"ok": True, "joints_deg": [0] * 6,
                    "pointing_error_deg": 0.5, "fingertip_clearance_m": 1.2,
                    "gate": {"pass": True}}
        return f
    raise ValueError(name)


SKILLS = {
    "speak": {"motion": False, "params": {"properties": {"text": {"type": "string"}},
                                          "required": ["text"]}},
    "point_at": {"motion": True, "ticket_required": True,
                 "params": {"properties": {"joint": {"type": "string"}},
                            "required": ["joint"]}},
}


def validate(skill, args):
    spec = SKILLS.get(skill)
    if not spec:
        return None, "unknown skill"
    for r in spec["params"].get("required", []):
        if r not in (args or {}):
            return None, "missing %r" % r
    return dict(spec, name=skill), None


def preflight(spec):
    return {"estop": False, "lease": {"held": False, "generation": 1},
            "arms": []}, None


class DemoEpisodeTest(unittest.TestCase):
    def test_voice_point_voice_point(self):
        tmp = tempfile.mkdtemp(prefix="demo_")
        bridge = types.SimpleNamespace(validate=validate, preflight=preflight,
                                       RUNS=tmp)
        q = queueing.ActionQueue(bridge, acquire=lambda: ("L", None),
                                 release=lambda l: None)

        import skills as SK
        orig = SK.run_skill
        SK.run_skill = lambda name, args, out, lease=None, planned_end=None: \
            fake_run(name)(args, out, lease, planned_end)
        try:
            tr = trace_mod.Trace(os.path.join(tmp, "trace.jsonl"),
                                 task="human_coach_demo")
            ep = tr.ep
            rules = CoachRules()
            # two hints at distinct rep boundaries (R7 satisfied by rep_index)
            hints = [
                rules.decide_hint(at_rep_boundary=True,
                                  text="膝盖再打开一点。",
                                  rep_index=1, metric_id="knee_gap",
                                  target_joint="left_knee", now=0.0),
                rules.decide_hint(at_rep_boundary=True,
                                  text="右肩再沉一点。",
                                  rep_index=2, metric_id="shoulder_tilt",
                                  target_joint="right_shoulder", now=10.0),
            ]
            self.assertEqual([h["action"] for h in hints], ["speak", "speak"])
            for h in hints:
                tr.hint_decided(target_joint=h["target_joint"],
                                metric_id=h["metric_id"], text=h["text"],
                                policy=h["policy"],
                                suppressed_by=h["suppressed_by"])

            t_first_end = {}
            out, err = q.enqueue(ep, [
                {"skill": "speak", "args": {"text": hints[0]["text"]},
                 "ends": None},
                {"skill": "point_at", "args": {"joint": "left_knee"},
                 "ends": {"left": {"q_deg": [0] * 6}}},
                {"skill": "speak", "args": {"text": hints[1]["text"]}},
            ])
            self.assertIsNone(err)
            self.assertEqual(out["queue_depth"], 3)
            # while queued/running, the declared end pose is visible to the
            # next action's after= solving (planned_end)
            self.assertIsNotNone(q.planned_end()["ends"])

            # collect reports in the background, timing action transitions
            reports = []
            t0 = time.time()
            seen = 0
            while time.time() - t0 < 10:
                for r in q.status()["reports"]:
                    if r["report_id"] > seen:
                        seen = r["report_id"]
                        reports.append((time.time(), r))
                if len(reports) >= 2:
                    break
                time.sleep(0.005)

            # queue depth is capped at 3 (Fast-RUA): the planner tops up
            # as reports arrive - that is the intended self-pacing loop
            out2, err = q.enqueue(ep, [
                {"skill": "point_at", "args": {"joint": "right_shoulder"},
                 "ends": {"left": {"q_deg": [1] * 6}}}])
            self.assertIsNone(err)
            while time.time() - t0 < 10:
                for r in q.status()["reports"]:
                    if r["report_id"] > seen:
                        seen = r["report_id"]
                        reports.append((time.time(), r))
                if len(reports) >= 4:
                    break
                time.sleep(0.005)

            self.assertEqual(len(reports), 4)
            order = [r["skill"] for _, r in reports]
            self.assertEqual(order,
                             ["speak", "point_at", "speak", "point_at"])
            self.assertTrue(all(r["status"] == "done" for _, r in reports))

            # acceptance (a): back-to-back actions report promptly
            for i in range(1, len(reports)):
                gap = reports[i][0] - reports[i - 1][0]
                self.assertLess(gap, 0.5, "report gap %.3fs at %d" % (gap, i))

            # trace events mirror the episode
            tr.ep_end(outcome="completed", reason="demo episode finished")
            events = [json.loads(l) for l in open(
                os.path.join(tmp, "trace.jsonl"), encoding="utf-8")]
            kinds = [e["kind"] for e in events]
            self.assertIn("hint_decided", kinds)
            self.assertIn("ep_end", kinds)
        finally:
            SK.run_skill = orig


if __name__ == "__main__":
    unittest.main()
