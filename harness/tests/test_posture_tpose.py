import json
import math
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import posture_rules as PR  # noqa: E402


def kp(x, y, s=0.9):
    return {"x": float(x), "y": float(y), "score": s}


def tpose_pose(left_deg=0.0, right_deg=0.0):
    """A person facing the camera in a T pose, optionally with each arm
    rotated away from the shoulder line by the given number of degrees.

    Positive degrees raise the arm above the shoulder line, negative drop it.
    COCO labels are anatomical: the person's left appears on the image right.
    """
    cx, sh_y = 320.0, 200.0
    hw = 100.0
    sh_l, sh_r = cx + hw, cx - hw
    arm = 180.0

    def wrist(sh_x, sign, deg):
        a = math.radians(deg)
        # sign=+1 -> outward to image right (person's left), -1 -> image left
        return kp(sh_x + sign * arm * math.cos(a), sh_y - arm * math.sin(a))

    return {
        "nose": kp(cx, 150),
        "left_shoulder": kp(sh_l, sh_y),
        "right_shoulder": kp(sh_r, sh_y),
        "left_wrist": wrist(sh_l, +1, left_deg),
        "right_wrist": wrist(sh_r, -1, right_deg),
        "left_hip": kp(cx + 80, 400),
        "right_hip": kp(cx - 80, 400),
    }


def by_name(ev, name, side=None):
    for m in ev["metrics"]:
        if m["metric"] == name and (side is None or m.get("side") == side):
            return m
    return None


class TposeMetricTest(unittest.TestCase):
    def test_level_tpose_is_reported_as_level(self):
        ev = PR.evaluate(tpose_pose())
        self.assertTrue(ev["ok"])
        self.assertIn("tpose", ev["summary"])
        self.assertTrue(ev["summary"]["tpose"]["level"], json.dumps(ev["summary"]))
        for side in ("left", "right"):
            m = by_name(ev, "arm_elevation_vs_shoulder_deg", side)
            self.assertIsNotNone(m)
            self.assertAlmostEqual(m["value"], 0.0, places=3)
            self.assertFalse(m["flagged"])
            self.assertTrue(m["view_dependent"])

    def test_arms_down_are_negative_and_flagged(self):
        ev = PR.evaluate(tpose_pose(-80.0, -80.0))
        self.assertFalse(ev["summary"]["tpose"]["level"])
        for side in ("left", "right"):
            m = by_name(ev, "arm_elevation_vs_shoulder_deg", side)
            self.assertAlmostEqual(m["value"], 80.0, places=3)
            self.assertEqual(m["direction"], "below_shoulder_line")
            self.assertTrue(m["flagged"])

    def test_one_arm_low_flags_only_that_side(self):
        ev = PR.evaluate(tpose_pose(left_deg=-15.0, right_deg=0.0))
        left = by_name(ev, "arm_elevation_vs_shoulder_deg", "left")
        right = by_name(ev, "arm_elevation_vs_shoulder_deg", "right")
        self.assertTrue(left["flagged"])
        self.assertFalse(right["flagged"])
        self.assertFalse(ev["summary"]["tpose"]["level"])
        self.assertAlmostEqual(ev["summary"]["tpose"]["left_deg"], -15.0, places=2)

    def test_metric_is_roll_invariant(self):
        base = PR.evaluate(tpose_pose(-12.0, 5.0))
        rolled = PR.evaluate(tpose_pose(-12.0, 5.0), roll_deg=0.0)
        self.assertEqual(base["summary"]["tpose"]["left_deg"],
                         rolled["summary"]["tpose"]["left_deg"])
        # rotating every point by the same angle must not change the elevation
        pts = tpose_pose(-12.0, 5.0)
        spun = PR.rotate_points(pts, 40.0)
        ev = PR.evaluate(spun)
        self.assertAlmostEqual(ev["summary"]["tpose"]["left_deg"],
                               base["summary"]["tpose"]["left_deg"], places=1)
        self.assertAlmostEqual(ev["summary"]["tpose"]["right_deg"],
                               base["summary"]["tpose"]["right_deg"], places=1)

    def test_arm_crossing_the_body_is_annotated(self):
        pts = tpose_pose()
        # 腕点落在身体内侧（手在胸前）：角度会超过 90 度，必须标 arm_crosses_body
        pts["left_wrist"] = kp(320.0, 300.0)
        ev = PR.evaluate(pts)
        m = by_name(ev, "arm_elevation_vs_shoulder_deg", "left")
        self.assertTrue(m["arm_crosses_body"])
        self.assertGreater(m["value"], 90.0)
        self.assertFalse(ev["summary"]["tpose"]["level"])

    def test_missing_wrist_is_reported_not_invented(self):
        pts = tpose_pose()
        del pts["left_wrist"]
        ev = PR.evaluate(pts)
        self.assertIsNone(by_name(ev, "arm_elevation_vs_shoulder_deg", "left"))
        self.assertNotIn("tpose", ev["summary"])
        self.assertTrue(any("arm_elevation_vs_shoulder_deg(left)" in n
                            for n in ev["notes"]), ev["notes"])


if __name__ == "__main__":
    unittest.main()
