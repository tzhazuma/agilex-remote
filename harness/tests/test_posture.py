import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import posture_rules as PR  # noqa: E402


def kp(x, y, s=0.9):
    return {"x": float(x), "y": float(y), "score": s}


def standing_pose(shoulder_dy=0.0, knee_gap=200, ankle_gap=200):
    """A person facing the camera, shoulders level, standing symmetric.

    COCO labels are anatomical: the person's left appears on the image right.
    """
    cx = 320.0
    hw = 200.0 / 2.0          # half shoulder width
    sh_l = cx + hw
    sh_r = cx - hw
    return {
        "nose": kp(cx, 150),
        "left_shoulder": kp(sh_l, 200),
        "right_shoulder": kp(sh_r, 200 + shoulder_dy),
        "left_elbow": kp(sh_l + 10, 300),
        "right_elbow": kp(sh_r - 10, 300),
        "left_wrist": kp(sh_l + 12, 390),
        "right_wrist": kp(sh_r - 12, 390),
        "left_hip": kp(cx + 80, 400),
        "right_hip": kp(cx - 80, 400),
        "left_knee": kp(cx + knee_gap / 2.0, 540),
        "right_knee": kp(cx - knee_gap / 2.0, 540),
        "left_ankle": kp(cx + ankle_gap / 2.0, 680),
        "right_ankle": kp(cx - ankle_gap / 2.0, 680),
    }


def by_name(ev, name):
    for m in ev["metrics"]:
        if m["metric"] == name:
            return m
    return None


class PostureRuleTest(unittest.TestCase):
    def test_symmetric_pose_is_not_flagged(self):
        ev = PR.evaluate(standing_pose())
        self.assertTrue(ev["ok"])
        self.assertEqual(ev["summary"]["actionable_flagged"], 0,
                         msg=json.dumps(ev["metrics"], ensure_ascii=False))
        m = by_name(ev, "shoulder_tilt_asymmetry")
        self.assertIsNotNone(m)
        self.assertAlmostEqual(m["value"], 0.0, places=5)
        self.assertFalse(m["view_dependent"])

    def test_shoulder_tilt_is_flagged_as_actionable(self):
        ev = PR.evaluate(standing_pose(shoulder_dy=50))
        m = by_name(ev, "shoulder_tilt_asymmetry")
        self.assertTrue(m["flagged"])
        self.assertEqual(m["severity"], "severe")
        self.assertIn("shoulder_tilt_asymmetry", ev["summary"]["actionable_metrics"])

    def test_knee_valgus_is_flagged_but_view_dependent(self):
        ev = PR.evaluate(standing_pose(knee_gap=80, ankle_gap=200))
        m = by_name(ev, "knee_gap_vs_ankle_gap")
        self.assertTrue(m["flagged"])
        self.assertTrue(m["view_dependent"])
        self.assertEqual(m["direction"], "knees_inward")
        # view dependent metrics are never actionable
        self.assertNotIn("knee_gap_vs_ankle_gap", ev["summary"]["actionable_metrics"])

    def test_metrics_are_invariant_to_image_roll(self):
        """The wrist camera image is rolled 30-50 deg; a level person must not
        look asymmetric once the roll is removed."""
        base = PR.evaluate(standing_pose())
        rolled = PR.rotate_points(standing_pose(), 35.0)
        # without compensation the rolled image must look asymmetric
        naive = PR.evaluate(rolled)
        naive_m = by_name(naive, "shoulder_tilt_asymmetry")
        self.assertTrue(naive_m["flagged"], "a rolled image should look tilted if not corrected")
        # with the camera roll supplied, it must match the level result
        fixed = PR.evaluate(rolled, roll_deg=35.0)
        fixed_m = by_name(fixed, "shoulder_tilt_asymmetry")
        base_m = by_name(base, "shoulder_tilt_asymmetry")
        self.assertAlmostEqual(fixed_m["value"], base_m["value"], places=4)
        self.assertEqual(fixed_m["severity"], base_m["severity"])
        self.assertFalse(fixed_m["flagged"])

    def test_missing_joints_are_skipped_with_a_note(self):
        pose = standing_pose()
        del pose["left_hip"]
        del pose["right_hip"]
        ev = PR.evaluate(pose)
        self.assertIsNone(by_name(ev, "hip_tilt_asymmetry"))
        self.assertTrue(any("hip_tilt_asymmetry" in n for n in ev["notes"]))

    def test_low_score_keypoints_are_dropped(self):
        pose = standing_pose()
        pose["left_knee"] = kp(320, 540, s=0.05)
        ev = PR.evaluate(pose, min_score=0.25)
        self.assertTrue(any("left_knee" in n for n in ev["notes"]))

    def test_torso_lean_measures_deviation_from_vertical(self):
        ev = PR.evaluate(standing_pose())
        m = by_name(ev, "torso_lean_deg")
        self.assertIsNotNone(m)
        self.assertAlmostEqual(abs(m["value"]), 0.0, delta=1.0,
                               msg="a level torso must read ~0 deg, got %s" % m["value"])
        self.assertFalse(m["flagged"])

    def test_thresholds_are_declared_as_uncalibrated(self):
        ev = PR.evaluate(standing_pose(shoulder_dy=50))
        m = by_name(ev, "shoulder_tilt_asymmetry")
        self.assertIn("not calibrated", m["threshold_source"])

    def test_summary_lists_actionable_and_view_dependent_separately(self):
        ev = PR.evaluate(standing_pose(shoulder_dy=50, knee_gap=80, ankle_gap=200))
        self.assertIn("shoulder_tilt_asymmetry", ev["summary"]["actionable_metrics"])
        self.assertIn("knee_gap_vs_ankle_gap", ev["summary"]["view_dependent_flagged"])


if __name__ == "__main__":
    unittest.main()
