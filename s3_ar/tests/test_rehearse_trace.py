#!/usr/bin/env python3
"""Offline test: rehearse.py emits trace/1 events when --trace-out is given.

Pose inference is stubbed with a synthetic person; the camera pose T is
computed from FK + hand-eye (local harness assets), K from geometry.json.
Run from s3_ar/:
    python -m unittest tests.test_rehearse_trace -v
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
S3AR = os.path.dirname(HERE)
sys.path.insert(0, S3AR)
os.environ["HARNESS_DIR"] = os.path.join(os.path.dirname(S3AR), "kimi-harness")

import rehearse


def _person(cx=320, hip_y=300, scale=1.0, asym=0):
    def kp(x, y, s=0.9):
        return {"x": x, "y": y, "score": s}
    k = {"nose": kp(cx, hip_y - 150 * scale),
         "left_shoulder": kp(cx - 40 * scale, hip_y - 120 * scale),
         "right_shoulder": kp(cx + 40 * scale, hip_y - (120 - asym) * scale),
         "left_hip": kp(cx - 25 * scale, hip_y),
         "right_hip": kp(cx + 25 * scale, hip_y),
         "left_knee": kp(cx - 25 * scale, hip_y + 70 * scale),
         "right_knee": kp(cx + 25 * scale, hip_y + 70 * scale),
         "left_ankle": kp(cx - 25 * scale, hip_y + 140 * scale),
         "right_ankle": kp(cx + 25 * scale, hip_y + 140 * scale),
         "left_elbow": kp(cx - 60 * scale, hip_y - 70 * scale),
         "right_elbow": kp(cx + 60 * scale, hip_y - 70 * scale)}
    return {"count": 1, "people": [{"score": 0.9, "box": [200, 50, 440, 460],
                                    "keypoints": k, "mean_joint_score": 0.9}],
            "timing_s": {}}


def _make_groundtruth():
    import numpy as np
    kin_dir = os.path.join(os.environ["HARNESS_DIR"], "assets", "kinematics")
    if kin_dir not in sys.path:
        sys.path.insert(0, kin_dir)
    from piper_kinematics import PiperKinematics
    kin = PiperKinematics(os.path.join(kin_dir, "piper_description.urdf"))
    he = json.loads(open(os.path.join(os.environ["HARNESS_DIR"], "assets",
                                      "handeye", "handeye_solution.json"),
                         encoding="utf-8").read())
    T = kin.fk(np.radians(np.zeros(6))) @ np.asarray(
        he["camera_to_link6"], dtype=float)
    tmp = tempfile.mkdtemp(prefix="rtgt_")
    gt = os.path.join(tmp, "gt.json")
    json.dump({"T_base_link_cam": T.tolist()}, open(gt, "w"))
    return gt


class RehearseTraceTest(unittest.TestCase):
    def _run(self, person):
        import person_geometry as PG
        import person_3d as P3D
        orig_pose = rehearse.run_pose
        orig_survey = PG.solve_survey
        orig_point = PG.solve_point
        orig_fit = P3D.fit_person_3d
        orig_j3d = rehearse.joints_3d_ray_plane
        rehearse.run_pose = lambda image, py, pi: person
        PG.solve_survey = lambda g, d, az: {
            "feasible": True, "joints_deg": [0, 0, 0, 0, 0, 0],
            "camera_height_m": 1.3, "camera_to_human_m": d,
            "pointing_axis_error_deg": 1.0}
        PG.solve_point = lambda g, tgt, center: {
            "feasible": True, "pointing_error_deg": 0.5,
            "fingertip_clearance_m": 1.2, "fingertip_to_body_axis_m": 1.3,
            "joints_deg": [0, 0, 0, 0, 0, 0],
            "gate": {"outside_bubble": True, "clearance_ok": True,
                     "within_reach": True, "pointing_ok": True, "pass": True}}
        P3D.fit_person_3d = lambda kps, T, K, arm_base_height_m=1.05: {
            "ok": True, "position_base_m": [2.0, 0.5],
            "position_source": "floor constraint (ankle plane)",
            "fit_quality": "fair"}
        rehearse.joints_3d_ray_plane = lambda kps, T, K, center_xy: {
            "left_knee": [2.0, 0.5, 0.5], "right_knee": [2.0, 0.6, 0.5]}
        try:
            gt = _make_groundtruth()
            img = os.path.join(S3AR, "live_left_now.jpg")
            if not os.path.exists(img):
                self.skipTest("no local jpeg available")
            tmp = tempfile.mkdtemp(prefix="rt_")
            tr = os.path.join(tmp, "trace.jsonl")
            argv = sys.argv
            sys.argv = ["rehearse.py", "--image", img, "--groundtruth", gt,
                        "--pose-py", "py", "--pose-infer", "pi",
                        "--arm", "left", "--trace-out", tr]
            try:
                code = rehearse.main()
            finally:
                sys.argv = argv
            self.assertEqual(code, 0)
            return [json.loads(l) for l in open(tr, encoding="utf-8")]
        finally:
            rehearse.run_pose = orig_pose
            PG.solve_survey = orig_survey
            PG.solve_point = orig_point
            P3D.fit_person_3d = orig_fit
            rehearse.joints_3d_ray_plane = orig_j3d

    def test_framing_ok_path_emits_full_chain(self):
        ev = self._run(_person(asym=25))   # right shoulder high -> flagged
        kinds = [e["kind"] for e in ev]
        self.assertIn("ep_start", kinds)
        self.assertIn("person_detected", kinds)
        self.assertIn("hint_decided", kinds)
        self.assertIn("ep_end", kinds)
        self.assertEqual(ev[-1]["outcome"], "completed")
        for e in ev:
            self.assertTrue(e["ep"])
            self.assertIsInstance(e["seq"], int)
            self.assertEqual(e["ver"], "trace/1")

    def test_framing_bad_path_emits_view_lost_and_aborted(self):
        ev = self._run(_person(hip_y=10))
        kinds = [e["kind"] for e in ev]
        self.assertIn("view_lost", kinds)
        self.assertEqual(ev[-1]["outcome"], "aborted")
        self.assertIn("framing", ev[-1].get("reason", ""))


if __name__ == "__main__":
    unittest.main()
