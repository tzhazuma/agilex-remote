#!/usr/bin/env python3
"""Local-only tests for skills_motion.py.

A fake robot is served on 127.0.0.1:<random port> with http.server; skills.API
is monkeypatched onto it.  Nothing here talks to the real robot.

Run from the kimi-harness directory:
    python -m unittest discover -s tests -t . -v
"""
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import skills  # noqa: E402
import skills_motion as SM  # noqa: E402


class FakeRobot:
    """Mutable robot state shared with the HTTP handler."""

    def __init__(self):
        self.lock = threading.Lock()
        self.odom_step = 0.02          # metres added to odom_x per /api/status GET
        self.odom_x = 0.0
        self.odom_y = 0.0
        self.publish_odom = True       # False -> chassis has no odom_x/odom_y
        self.reverse_after = None      # after N status GETs, odom_x goes backwards
        self.gets = 0
        self.arm_gain = 1.0            # fake servo lag factor
        self.fail_drive_on = None      # 1-based /api/drive request that returns 500
        self.joints = {"left": [0.0] * 6, "right": [0.0] * 6}
        self.gripper = {"left": 0.0, "right": 0.0}
        self.drive_requests = []
        self.arm_requests = []
        self.gripper_requests = []

    def status(self):
        with self.lock:
            self.gets += 1
            if self.odom_step:
                if self.reverse_after is not None and self.gets > self.reverse_after:
                    self.odom_x -= abs(self.odom_step)
                else:
                    self.odom_x += self.odom_step
            chassis = {"lin_x": 0.0, "ang_z": 0.0, "battery_v": 24.1, "error_code": 0}
            if self.publish_odom:
                chassis["odom_x"] = round(self.odom_x, 6)
                chassis["odom_y"] = round(self.odom_y, 6)
            arms = []
            for side in ("left", "right"):
                arms.append({
                    "side": side,
                    "joints_deg": [round(v, 3) for v in self.joints[side]],
                    "gripper_deg": round(self.gripper[side], 2),
                    "mode": "ok",
                    "faults": [],
                    "feedback_age_s": 0.01,
                })
            return {
                "estop": False,
                "lease": {"held": False, "controller": None, "expires_in": 30, "generation": 0},
                "chassis": chassis,
                "arms": arms,
                "recorder": {"active": False, "episode": None},
            }


def make_handler(fake):
    class Handler(BaseHTTPRequestHandler):
        server_version = "fake-robot/0"

        def log_message(self, fmt, *a):
            pass

        def _json(self, code, payload):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode())
            except Exception:
                return {}

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/api/status":
                return self._json(200, fake.status())
            return self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self._body()
            if path == "/api/drive":
                with fake.lock:
                    fake.drive_requests.append(dict(body))
                    idx = len(fake.drive_requests)
                if fake.fail_drive_on is not None and idx == fake.fail_drive_on:
                    return self._json(500, {"ok": False, "error": "injected drive failure"})
                return self._json(200, {"ok": True, "applied": body})
            if path == "/api/arm":
                with fake.lock:
                    fake.arm_requests.append(dict(body))
                    side = "left" if int(body.get("arm", 0)) == 0 else "right"
                    j = int(body.get("joint", 0))
                    fake.joints[side][j] += float(body.get("delta_deg", 0.0)) * fake.arm_gain
                    value = fake.joints[side][j]
                return self._json(200, {"ok": True, "joints_deg": [round(value, 3)]})
            if path == "/api/gripper":
                with fake.lock:
                    fake.gripper_requests.append(dict(body))
                    side = "left" if int(body.get("arm", 0)) == 0 else "right"
                    fake.gripper[side] = max(0.0, min(70.0, fake.gripper[side] + float(body.get("delta_deg", 0.0))))
                    value = fake.gripper[side]
                return self._json(200, {"ok": True, "gripper_deg": round(value, 2)})
            return self._json(404, {"ok": False, "error": "not found"})

    return Handler


class MotionTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRobot()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.fake))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self._old_api = skills.API
        skills.API = "http://127.0.0.1:%d" % self.server.server_address[1]

        self._old_consts = {k: getattr(SM, k) for k in
                            ("TICK_S", "ODOM_PROBE_S", "ARM_STEP_S", "GRIPPER_STEP_S",
                             "READBACK_WAIT_S", "GRIPPER_READBACK_S")}
        SM.TICK_S = 0.02
        SM.ODOM_PROBE_S = 0.05
        SM.ARM_STEP_S = 0.005
        SM.GRIPPER_STEP_S = 0.005
        SM.READBACK_WAIT_S = 0.02
        SM.GRIPPER_READBACK_S = 0.02
        self._old_limits = dict(SM.LIMITS)

        self.out = tempfile.mkdtemp(prefix="kimi-motion-")

    def tearDown(self):
        skills.API = self._old_api
        for k, v in self._old_consts.items():
            setattr(SM, k, v)
        SM.LIMITS.clear()
        SM.LIMITS.update(self._old_limits)
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.out, ignore_errors=True)

    # ------------------------------------------------------------ helpers
    def artifact(self, name):
        path = os.path.join(self.out, name + ".json")
        self.assertTrue(os.path.exists(path), "missing artifact %s" % path)
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def drive_bodies(self):
        return list(self.fake.drive_requests)

    # ------------------------------------------------------------ drive
    def test_drive_distance_reaches_target(self):
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.10}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertFalse(r["aborted"])
        self.assertAlmostEqual(r["planned_m"], 0.10, places=3)
        self.assertGreaterEqual(r["measured_m"], 0.095)
        self.assertLessEqual(abs(r["error_mm"]), 6.0)
        self.assertTrue(r["zero_velocity"]["sent"])
        self.assertEqual(r["zero_velocity"]["response"].get("ok"), True)
        bodies = self.drive_bodies()
        self.assertTrue(all(b["lin"] > 0 for b in bodies[:-1]), bodies)
        self.assertEqual(bodies[-1], {"lin": 0.0, "ang": 0.0})
        self.assertEqual(len(r["samples"]), r["steps"])
        art = self.artifact("drive_distance")
        self.assertEqual(art["measured_m"], r["measured_m"])
        self.assertEqual(len(art["samples"]), r["steps"])

    def test_drive_distance_clamps_overshoot(self):
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.5}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["clamped"])
        self.assertAlmostEqual(r["requested_m"], 0.25, places=3)
        self.assertAlmostEqual(r["planned_m"], 0.25, places=3)
        self.assertTrue(all(b["lin"] <= 0.12 for b in self.drive_bodies()))

    def test_drive_distance_reverse_uses_negative_lin(self):
        r = SM.skill_drive_distance(self.out, {"distance_m": -0.08, "speed_mps": 0.05}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["direction"], "reverse")
        self.assertTrue(all(b["lin"] < 0 for b in self.drive_bodies()[:-1]))

    def test_drive_refuses_when_odom_frozen(self):
        """Frozen odom on a parked robot is only provable by a bounded pulse.

        Contract: at most one probe command (speed <= 0.05 m/s), then zero,
        then abort - never a sustained drive on dead odometry.
        """
        self.fake.odom_step = 0.0
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.1}, "lease-1")
        self.assertFalse(r["ok"])
        self.assertIn("odometry unavailable", r["error"])
        self.assertEqual(r["commands_sent"], 0, "no distance-driving commands")
        self.assertEqual(r["probe_commands"], 2, "one probe + one zero")
        bodies = self.drive_bodies()
        self.assertLessEqual(len([b for b in bodies if b["lin"] != 0]), 1,
                             "at most one non-zero command")
        self.assertTrue(all(abs(b["lin"]) <= 0.05 for b in bodies),
                        "probe must be slow: %r" % bodies)
        self.assertEqual(bodies[-1], {"lin": 0.0, "ang": 0.0}, "must end at zero")
        self.artifact("drive_distance")

    def test_drive_refuses_when_odom_fields_missing(self):
        self.fake.publish_odom = False
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.1}, "lease-1")
        self.assertFalse(r["ok"])
        self.assertIn("odometry unavailable", r["error"])
        self.assertEqual(self.drive_bodies(), [])

    def test_drive_timeout_stops_with_zero_velocity(self):
        self.fake.odom_step = 0.0005     # far too slow to reach 0.2 m
        SM.LIMITS["drive_distance"] = 0.3
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.2}, "lease-1")
        self.assertFalse(r["ok"])
        self.assertTrue(r["aborted"])
        self.assertIn("timeout", r["error"])
        self.assertLess(r["measured_m"], 0.05)
        self.assertEqual(self.drive_bodies()[-1], {"lin": 0.0, "ang": 0.0})
        self.assertTrue(r["zero_velocity"]["sent"])

    def test_drive_aborts_on_reversal(self):
        self.fake.odom_step = 0.01
        self.fake.reverse_after = self.fake.gets + 3
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.25}, "lease-1")
        self.assertFalse(r["ok"])
        self.assertIn("reversing", r["error"])
        self.assertEqual(self.drive_bodies()[-1], {"lin": 0.0, "ang": 0.0})

    def test_drive_exception_still_sends_zero_velocity(self):
        self.fake.odom_step = 0.02
        self.fake.fail_drive_on = 2      # 2nd forward command returns HTTP 500
        r = SM.skill_drive_distance(self.out, {"distance_m": 0.2}, "lease-1")
        self.assertFalse(r["ok"])
        self.assertTrue(r["aborted"])
        self.assertIn("exception", r["error"])
        bodies = self.drive_bodies()
        self.assertEqual(bodies[-1], {"lin": 0.0, "ang": 0.0})
        self.assertTrue(r["zero_velocity"]["sent"])
        self.assertEqual(r["zero_velocity"]["response"].get("ok"), True)

    def test_drive_zero_sends_stop(self):
        r = SM.skill_drive_stop(self.out, {}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.drive_bodies(), [{"lin": 0.0, "ang": 0.0}])
        self.artifact("drive_stop")

    def test_turn_angle_is_open_loop_with_zero_stop(self):
        r = SM.skill_turn_angle(self.out, {"angle_deg": 5}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["note"], "open-loop, verify with markers")
        self.assertAlmostEqual(r["planned_deg"], 5.0, places=3)
        expected = math.radians(5.0) / SM.TURN_RATE_RAD_S
        self.assertLess(abs(r["duration_s"] - expected), 0.35)
        bodies = self.drive_bodies()
        self.assertEqual(bodies[-1], {"lin": 0.0, "ang": 0.0})
        self.assertTrue(any(b["ang"] > 0 and b["lin"] == 0.0 for b in bodies[:-1]))
        self.assertIsNotNone(r["status_after"])

    def test_turn_angle_clamps_and_reverses(self):
        r = SM.skill_turn_angle(self.out, {"angle_deg": -40}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["clamped"])
        self.assertAlmostEqual(r["requested_deg"], -15.0, places=3)
        self.assertTrue(all(b["ang"] < 0 for b in self.drive_bodies()[:-1]))

    # ------------------------------------------------------------ arm
    def test_move_joint_two_degree_segments(self):
        r = SM.skill_move_joint(self.out, {"arm": 0, "joint": 2, "delta_deg": 9}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["steps"], 5)          # 2+2+2+2+1
        deltas = [b["delta_deg"] for b in self.fake.arm_requests]
        self.assertEqual(len(deltas), 5)
        self.assertEqual(deltas, [2.0, 2.0, 2.0, 2.0, 1.0])
        self.assertAlmostEqual(r["moved_deg"], 9.0, places=2)
        self.assertAlmostEqual(r["after_deg"][2], 9.0, places=2)
        self.assertNotIn("lag_warning", r)
        self.artifact("move_joint")

    def test_move_joint_clamps_delta_and_flags_lag(self):
        self.fake.arm_gain = 0.5                 # servo only delivers half
        r = SM.skill_move_joint(self.out, {"arm": 1, "joint": 0, "delta_deg": -25}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["clamped"])
        self.assertAlmostEqual(r["requested_delta"], -10.0, places=3)
        self.assertTrue(r.get("lag_warning"))
        self.assertAlmostEqual(r["moved_deg"], -5.0, places=2)

    def test_move_joint_rejects_bad_args(self):
        for args in ({"arm": 0, "joint": 2, "delta_deg": float("nan")},
                     {"arm": 0, "joint": 2, "delta_deg": "abc"},
                     {"arm": 9, "joint": 0, "delta_deg": 1}):
            r = SM.skill_move_joint(self.out, args, "lease-1")
            self.assertFalse(r["ok"], args)
        self.assertEqual(self.fake.arm_requests, [])

    # ------------------------------------------------------------ gripper
    def test_gripper_moves_to_open_boundary(self):
        r = SM.skill_set_gripper(self.out, {"arm": 0, "target_deg": 70}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["before_deg"], 0.0)
        self.assertEqual(r["after_deg"], 70.0)
        self.assertEqual(r["steps"], 14)         # 70 / 5
        self.assertTrue(all(abs(b["delta_deg"]) <= 5.0 for b in self.fake.gripper_requests))
        self.artifact("set_gripper")

    def test_gripper_moves_to_closed_boundary(self):
        self.fake.gripper["left"] = 70.0
        r = SM.skill_set_gripper(self.out, {"arm": 0, "target_deg": 0}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["before_deg"], 70.0)
        self.assertEqual(r["after_deg"], 0.0)
        self.assertEqual(r["steps"], 14)
        self.assertTrue(all(b["delta_deg"] < 0 for b in self.fake.gripper_requests))

    def test_gripper_clamps_target_above_range(self):
        r = SM.skill_set_gripper(self.out, {"arm": 0, "target_deg": 100}, "lease-1")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["clamped"])
        self.assertEqual(r["target_deg"], 70.0)
        self.assertEqual(r["after_deg"], 70.0)

    # ------------------------------------------------------------ catalog
    def test_catalog_fragment_matches_implementation(self):
        path = os.path.join(ROOT, "catalog_fragments", "motion.json")
        with open(path, encoding="utf-8") as f:
            frag = json.load(f)
        names = [s["name"] for s in frag["skills"]]
        self.assertEqual(sorted(names), sorted(SM.MOTION))
        for spec in frag["skills"]:
            self.assertTrue(spec["motion"])
            self.assertEqual(spec["params"]["type"], "object")
            self.assertFalse(spec["params"]["additionalProperties"])
            self.assertIn("limit_s", spec)
            self.assertEqual(SM.LIMITS[spec["name"]], float(spec["limit_s"]))
            self.assertTrue(spec.get("description"))
        turn = next(s for s in frag["skills"] if s["name"] == "turn_angle")
        self.assertTrue(turn.get("requires_verified"))

    def test_move_joint_throttles_same_joint(self):
        """J5 overheated on 2026-12-01 after 8 x 10 deg in ~4 s; refuse that."""
        SM.THROTTLE_WINDOW_S = 30.0
        SM.THROTTLE_MAX_DEG = 20.0
        SM._recent_moves.clear()
        ok = SM.skill_move_joint(self.out, {"arm": 1, "joint": 4, "delta_deg": 10}, "lease-1")
        self.assertTrue(ok["ok"], ok)
        ok = SM.skill_move_joint(self.out, {"arm": 1, "joint": 4, "delta_deg": 10}, "lease-1")
        self.assertTrue(ok["ok"], ok)
        blocked = SM.skill_move_joint(self.out, {"arm": 1, "joint": 4, "delta_deg": 10}, "lease-1")
        self.assertFalse(blocked["ok"])
        self.assertTrue(blocked.get("throttled"))
        self.assertIn("limit is 20 deg", blocked["error"])
        # a different joint is unaffected
        other = SM.skill_move_joint(self.out, {"arm": 1, "joint": 3, "delta_deg": 10}, "lease-1")
        self.assertTrue(other["ok"], other)
        SM._recent_moves.clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
