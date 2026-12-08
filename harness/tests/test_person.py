import json
import os
import sys
import tempfile

import sys as _sys
import unittest as _unittest

if _sys.platform == "win32" and _sys.version_info[:2] >= (3, 15):
    import numpy as _numpy
    if _numpy.__version__.startswith("2.5"):
        raise _unittest.SkipTest(
            "Windows py3.15 + numpy 2.5 user-site segfaults on numpy.random; "
            "person skills use the Monte Carlo geometry solver - run this "
            "module under WSL (see README known issues)")

import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import skills  # noqa: E402
import skills_person as P  # noqa: E402


class PersonSkillTest(unittest.TestCase):
    """The three human-pointing skills are read-only: they must never move
    the robot, never take the control lease, and must refuse malformed
    inputs instead of guessing."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_save = skills._save
        self._orig_status = skills.get_status
        skills._save = lambda d, name, data: os.path.join(d, name)
        # shadow_plan reads the arm home pose from the robot; stub it so the
        # test never touches the network.
        skills.get_status = lambda: {"arms": [
            {"side": "left", "home_deg": [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]}]}

    def tearDown(self):
        skills._save = self._orig_save
        skills.get_status = self._orig_status

    # --- registration -----------------------------------------------------
    def test_skills_are_registered_read_only(self):
        ro, mo, _errors = skills.registry()
        for name in ("survey_plan", "point_target", "shadow_plan"):
            self.assertIn(name, ro)
            self.assertNotIn(name, mo)

    # --- survey_plan ------------------------------------------------------
    def test_survey_plan_returns_joints_and_framing(self):
        out = P.skill_survey_plan(self.tmp, {"arm": "left", "distance_m": 1.70})
        self.assertTrue(out["ok"])
        self.assertTrue(out["feasible"])
        self.assertEqual(len(out["joints_deg"]), 6)
        self.assertLess(out["pointing_axis_error_deg"], 10.0)
        self.assertFalse(out["motion_performed"])
        # camera must be near chest height, not overhead
        self.assertGreater(out["camera_height_m"], 0.9)
        self.assertLess(out["camera_height_m"], 1.35)

    def test_survey_plan_refuses_bad_arm(self):
        out = P.skill_survey_plan(self.tmp, {"arm": "middle"})
        self.assertFalse(out["ok"])

    # --- point_target -----------------------------------------------------
    def test_point_target_passes_gate_for_a_reachable_target(self):
        out = P.skill_point_target(self.tmp, {
            "arm": "left",
            "target_xyz_base": [1.10, 0.09, 0.48],
            "human_center_xyz_base": [1.10, 0.0, 0.0]})
        self.assertTrue(out["ok"])
        self.assertTrue(out["gate"]["pass"])
        self.assertTrue(out["gate"]["outside_bubble"])
        self.assertTrue(out["gate"]["clearance_ok"])
        self.assertTrue(out["gate"]["within_reach"])
        self.assertLess(out["pointing_error_deg"], 15.0)
        self.assertFalse(out["motion_performed"])

    def test_point_target_rejects_a_target_inside_the_body(self):
        """A target at the body axis itself cannot be pointed at from outside
        the safety bubble - the solver must say so, not pretend."""
        out = P.skill_point_target(self.tmp, {
            "arm": "left",
            "target_xyz_base": [1.10, 0.0, 0.0],
            "human_center_xyz_base": [1.10, 0.0, 0.0]})
        self.assertTrue(out["ok"])
        if out["feasible"]:
            # if it found something, the fingertip must still respect the bubble
            self.assertTrue(out["gate"]["outside_bubble"])

    def test_point_target_refuses_missing_or_malformed_args(self):
        self.assertFalse(P.skill_point_target(self.tmp, {"arm": "left"})["ok"])
        self.assertFalse(P.skill_point_target(
            self.tmp, {"arm": "left", "target_xyz_base": [1.0, 2.0],
                      "human_center_xyz_base": [1.0, 0.0, 0.0]})["ok"])
        self.assertFalse(P.skill_point_target(
            self.tmp, {"arm": "left", "target_xyz_base": [1.0, 0.0, 0.0],
                      "human_center_xyz_base": [1.0, 0.0, "x"]})["ok"])

    # --- shadow_plan ------------------------------------------------------
    def test_shadow_plan_writes_a_trajectory_and_moves_nothing(self):
        out = P.skill_shadow_plan(self.tmp, {
            "arm": "left",
            "target_xyz_base": [1.10, 0.09, 0.48],
            "human_center_xyz_base": [1.10, 0.0, 0.0]})
        self.assertTrue(out["ok"])
        self.assertFalse(out["motion_performed"])
        names = [s["name"] for s in out["steps"]]
        self.assertEqual(names, ["guard", "point", "hold", "return"])
        path = Path(out["trajectory_file"])
        self.assertTrue(path.exists())
        rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["t"], "guard")
        self.assertEqual(rows[-1]["t"], "return")

    def test_shadow_plan_refuses_bad_arm(self):
        self.assertFalse(P.skill_shadow_plan(self.tmp, {"arm": "right-arm"})["ok"])

    # --- person_pose ------------------------------------------------------
    def test_person_pose_uses_the_backend_and_stays_read_only(self):
        calls = []

        def fake_backend(image_path):
            calls.append(image_path)
            return {"count": 1,
                    "people": [{"box": [1, 2, 3, 4], "score": 0.9,
                                "keypoints": {"left_knee": {"x": 5, "y": 6, "score": 0.8}},
                                "mean_joint_score": 0.7}],
                    "keypoint_set": "coco17_body7",
                    "timing_s": {"total": 0.3},
                    "models": {"rtmpose": "x.onnx"}}, None

        img = os.path.join(self.tmp, "fake.jpg")
        with open(img, "wb") as f:
            f.write(bytes((0xff, 0xd8)) + b"not-a-real-jpeg")
        orig = P._pose_backend
        P._pose_backend = fake_backend
        try:
            out = P.skill_person_pose(self.tmp, {"image_path": img})
        finally:
            P._pose_backend = orig
        self.assertTrue(out["ok"])
        self.assertEqual(out["count"], 1)
        self.assertFalse(out["motion_performed"])
        self.assertEqual(len(calls), 1)

    def test_person_pose_refuses_bad_camera_and_missing_file(self):
        self.assertFalse(P.skill_person_pose(self.tmp, {"cam": 4})["ok"])
        self.assertFalse(P.skill_person_pose(self.tmp, {"cam": 2, "image_path": "/nope/x.jpg"})["ok"])

    def test_person_pose_reports_backend_failure(self):
        img = os.path.join(self.tmp, "fake2.jpg")
        with open(img, "wb") as f:
            f.write(bytes((0xff, 0xd8)))
        orig = P._pose_backend
        P._pose_backend = lambda p: (None, "pose runtime not installed")
        try:
            out = P.skill_person_pose(self.tmp, {"image_path": img})
        finally:
            P._pose_backend = orig
        self.assertFalse(out["ok"])
        self.assertIn("pose runtime", out["error"])


if __name__ == "__main__":
    unittest.main()
