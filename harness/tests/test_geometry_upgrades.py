"""Offline checks for the geometry upgrades, validated on AR groundtruth.

Covers:
  * person_3d.facing_yaw / posture_class / dist_from_bone_m / observability;
  * the  and  planning contracts of point_target / shadow_plan.

No robot, no camera, no network.  The AR frames under s3_ar/runs carry a
groundtruth T_base_link_cam, K and true human_joints_base, so the
geometry can be scored against a known answer.

Environment note: Windows CPython 3.15 with the broken user-site numpy 2.5.x
segfaults inside import numpy.random (solve_survey/point Monte Carlo).
Skip the whole module there - run these tests under WSL instead.
"""
import json
import math
import os
import sys
import unittest

if sys.platform == "win32" and sys.version_info[:2] >= (3, 15):
    import numpy
    if numpy.__version__.startswith("2.5"):
        raise unittest.SkipTest(
            "Windows py3.15 + numpy 2.5 user-site segfaults on numpy.random; "
            "run geometry tests under WSL (see README known issues)")

import json as _json  # noqa: E402
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import person_3d as P3D  # noqa: E402
import skills  # noqa: E402
import skills_person as SP  # noqa: E402

RUNS = HERE.parent / "s3_ar" / "runs"
LIVE_Q = [24.214, 0.901, -0.625, -51.787, 12.326, 30.818]   # AR survey pose
HOME_Q = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]
TARGET_ARGS = {"arm": "left", "target_xyz_base": [1.10, 0.09, 0.48],
               "human_center_xyz_base": [1.10, 0.0, 0.0]}


def _angle_diff(a, b):
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _load_gt(tag):
    path = RUNS / ("%s_groundtruth.json" % tag)
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _keypoints(gt):
    """AR groundtruth pixels as a keypoint dict (head -> nose for the model)."""
    out = {}
    for name, uv in gt["projected_uv"].items():
        key = "nose" if name == "head" else name
        if key in P3D.CANONICAL:
            out[key] = {"x": float(uv[0]), "y": float(uv[1]), "score": 1.0}
    return out


def _true_facing(gt):
    R = gt["person_R_base"]          # columns are the person axes in base_link
    return math.degrees(math.atan2(R[1][0], R[0][0]))


def _fit(gt):
    return P3D.fit_person_3d(_keypoints(gt),
                             np.asarray(gt["T_base_link_cam"], float),
                             np.asarray(gt["K"], float),
                             arm_base_height_m=gt["arm_base_height_m"])


def _body(hip_z, knee_z, shoulder_z, shoulder_fwd=0.0):
    return {
        "left_hip": [0.0, 0.10, hip_z], "right_hip": [0.0, -0.10, hip_z],
        "left_knee": [0.0, 0.09, knee_z], "right_knee": [0.0, -0.09, knee_z],
        "left_shoulder": [shoulder_fwd, 0.20, shoulder_z],
        "right_shoulder": [shoulder_fwd, -0.20, shoulder_z],
        "head": [shoulder_fwd, 0.0, shoulder_z + 0.20],
        "neck": [shoulder_fwd, 0.0, shoulder_z + 0.05],
    }


class Person3DGeometryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stand = _load_gt("left_stand")
        cls.squat = _load_gt("left_squat")

    def _need(self, gt):
        if gt is None:
            self.skipTest("AR groundtruth not present under %s" % RUNS)

    # --- facing -----------------------------------------------------------
    def test_facing_yaw_matches_groundtruth_on_the_standing_frame(self):
        self._need(self.stand)
        gt = self.stand
        out = P3D.facing_yaw(gt["joints_base"])
        self.assertTrue(out["ok"], out.get("error"))
        err = _angle_diff(out["yaw_deg"], _true_facing(gt))
        self.assertLess(err, 15.0, "facing error %.1f deg" % err)
        self.assertFalse(out["degraded"])
        self.assertGreater(out["confidence"], 0.8)

    def test_facing_yaw_survives_the_fit_pipeline(self):
        """Same frame, but through 2D keypoints -> fit -> 3D joints -> facing."""
        self._need(self.stand)
        fit = _fit(self.stand)
        out = fit["facing_yaw"]
        self.assertTrue(out["ok"], out.get("error"))
        err = _angle_diff(out["yaw_deg"], _true_facing(self.stand))
        self.assertLess(err, 15.0, "facing error %.1f deg" % err)
        self.assertEqual(fit["facing_yaw_deg"], out["yaw_deg"])

    def test_facing_yaw_degrades_when_shoulders_are_collinear(self):
        joints = {"head": [0.0, 0.0, 0.30],
                  "right_shoulder": [0.0, 0.0, 0.0],
                  "left_shoulder": [0.0, 0.002, 0.20]}
        out = P3D.facing_yaw(joints)
        self.assertTrue(out["ok"])
        self.assertTrue(out["degraded"])
        self.assertLess(out["confidence"], 0.35)

    # --- posture ----------------------------------------------------------
    def test_deep_squat_is_classified_standing(self):
        """research-F gamma table: standing and deep squat share 0 deg."""
        self._need(self.squat)
        out = P3D.posture_class(self.squat["joints_base"],
                                floor_z=-self.squat["arm_base_height_m"])
        self.assertTrue(out["ok"], out.get("error"))
        self.assertEqual(out["posture_class"], "standing")
        self.assertEqual(out["gamma_hint_deg"], 0)

    def test_posture_rules_cover_all_three_classes(self):
        floor = -1.05
        stand = _body(-0.10, -0.57, 0.40)
        bend = _body(-0.10, -0.57, 0.15, shoulder_fwd=0.60)
        lying = _body(-0.90, -0.93, -0.85, shoulder_fwd=0.45)
        self.assertEqual(P3D.posture_class(stand, floor_z=floor)["posture_class"],
                         "standing")
        self.assertEqual(P3D.posture_class(bend, floor_z=floor)["posture_class"],
                         "bending")
        self.assertEqual(P3D.posture_class(lying, floor_z=floor)["posture_class"],
                         "lying")
        self.assertEqual(P3D.posture_class(bend, floor_z=floor)["gamma_hint_deg"], 45)
        self.assertEqual(P3D.posture_class(lying, floor_z=floor)["gamma_hint_deg"], 90)

    # --- distance ---------------------------------------------------------
    def test_bone_distance_is_adopted_when_it_agrees_with_the_ankle_plane(self):
        self._need(self.stand)
        gt = self.stand
        kps = _keypoints(gt)
        bone = P3D.dist_from_bone_m(kps, np.asarray(gt["K"], float))
        self.assertTrue(bone["ok"], bone.get("error"))
        self.assertGreater(bone["depth_m"], 0.5)

        fit = _fit(gt)
        self.assertIsNotNone(fit["dist_agreement_m"])
        self.assertLess(fit["dist_agreement_m"], 0.15)
        self.assertEqual(fit["dist_source"], "bone")
        # the adopted position is still the true ground point
        err = math.hypot(fit["position_base_m"][0] - gt["human_center_base"][0],
                         fit["position_base_m"][1] - gt["human_center_base"][1])
        self.assertLess(err, 0.15, "adopted position off by %.3f m" % err)

    def test_bone_distance_is_rejected_when_it_disagrees(self):
        """In the squat the torso is foreshortened, so the ankle plane stays."""
        self._need(self.squat)
        fit = _fit(self.squat)
        self.assertGreater(fit["dist_agreement_m"], 0.15)
        self.assertEqual(fit["dist_source"], "ankle_plane")
        err = math.hypot(fit["position_base_m"][0] - self.squat["human_center_base"][0],
                         fit["position_base_m"][1] - self.squat["human_center_base"][1])
        self.assertLess(err, 0.05)

    # --- observability ----------------------------------------------------
    def test_observability_lists_low_confidence_keypoints(self):
        self._need(self.stand)
        kps = _keypoints(self.stand)
        kps["left_knee"]["score"] = 0.1
        out = P3D.observability(kps, threshold=0.3)
        self.assertIn("left_knee", out["low_confidence"])
        self.assertIn("left_shoulder", out["high_confidence"])
        self.assertNotIn("left_knee", out["high_confidence"])
        self.assertEqual(out["n_low"], 1)
        self.assertFalse(out["presence_gate"]["wired"])


class PlanningContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_save = skills._save
        self._orig_status = skills.get_status
        skills._save = lambda d, name, data: os.path.join(d, name)
        skills.get_status = lambda: {"arms": [
            {"side": "left", "joints_deg": list(LIVE_Q), "home_deg": list(HOME_Q)}]}

    def tearDown(self):
        skills._save = self._orig_save
        skills.get_status = self._orig_status

    def test_after_changes_the_solution(self):
        zero = SP.skill_point_target(self.tmp, dict(TARGET_ARGS,
                                                    after={"q_deg": [0.0] * 6}))
        now = SP.skill_point_target(self.tmp, dict(TARGET_ARGS, after="now"))
        self.assertTrue(zero["ok"], zero.get("error"))
        self.assertTrue(now["ok"], now.get("error"))
        self.assertTrue(zero["gate"]["pass"])
        self.assertTrue(now["gate"]["pass"])
        self.assertNotEqual(zero["joints_deg"], now["joints_deg"])
        self.assertEqual(zero["start_from"]["source"], "explicit")
        self.assertEqual(now["start_from"]["source"], "now")
        self.assertNotEqual(zero["joints_deg"], list(LIVE_Q))

    def test_now_and_explicit_same_pose_are_consistent(self):
        now = SP.skill_point_target(self.tmp, dict(TARGET_ARGS, after="now"))
        explicit = SP.skill_point_target(self.tmp, dict(TARGET_ARGS,
                                                       after={"q_deg": list(LIVE_Q)}))
        planned = SP.skill_point_target(self.tmp, dict(TARGET_ARGS, after="planned_end"),
                                        planned_end={"left": {"q_deg": list(LIVE_Q)}})
        self.assertTrue(now["ok"], now.get("error"))
        self.assertEqual(now["joints_deg"], explicit["joints_deg"])
        self.assertEqual(now["joints_deg"], planned["joints_deg"])
        self.assertEqual(planned["start_from"]["source"], "planned_end")

    def test_planned_end_without_a_plan_is_an_error(self):
        out = SP.skill_point_target(self.tmp, dict(TARGET_ARGS, after="planned_end"))
        self.assertFalse(out["ok"])
        self.assertIn("planned_end", out["error"])

    def test_shadow_plan_receipt_carries_inferred_ends(self):
        out = SP.skill_shadow_plan(self.tmp, dict(TARGET_ARGS))
        self.assertTrue(out["ok"], out.get("error"))
        self.assertEqual(out["ends_source"], "inferred")
        self.assertEqual(out["ends"]["left"]["q_deg"], HOME_Q)

    def test_shadow_plan_honours_declared_ends(self):
        declared = {"left": {"q_deg": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]},
                    "chassis": {"x_m": 0.1}}
        out = SP.skill_shadow_plan(self.tmp, dict(TARGET_ARGS, ends=declared))
        self.assertTrue(out["ok"], out.get("error"))
        self.assertEqual(out["ends_source"], "declared")
        self.assertEqual(out["ends"], declared)
        self.assertIn("chassis", out["ends"])

    def test_shadow_plan_accepts_planned_end_without_using_it(self):
        out = SP.skill_shadow_plan(self.tmp, dict(TARGET_ARGS),
                                   planned_end={"left": {"q_deg": list(LIVE_Q)}})
        self.assertTrue(out["ok"], out.get("error"))
        self.assertTrue(out["planned_end_received"])


if __name__ == "__main__":
    unittest.main()
