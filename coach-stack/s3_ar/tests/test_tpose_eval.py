#!/usr/bin/env python3
"""Offline tests for the T-Pose evaluator (s3_ar/tpose_eval.py)."""
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import tpose_eval


def kp(x, y, s=0.95):
    return {"x": float(x), "y": float(y), "score": s}


def make_tpose(shoulder_dy=0.0, left_pitch=0.0, right_pitch=0.0,
               left_elbow_deg=180.0, right_elbow_deg=180.0):
    """Build a synthetic T-Pose keypoint set in image coordinates."""
    cx, cy = 320, 240
    ls = (cx - 60, cy + shoulder_dy / 2.0)
    rs = (cx + 60, cy - shoulder_dy / 2.0)
    lh, rh = (cx - 25, cy + 110), (cx + 25, cy + 110)

    def arm(sh, side, pitch_deg, elbow_deg):
        ang = math.radians(pitch_deg)
        ux, uy = (1.0 if side == "left" else -1.0), math.tan(ang) * (1 if side == "left" else 1)
        # direction along the arm (outwards and up/down by pitch)
        dx = ux * math.cos(ang)
        dy = -ux * math.sin(ang) * (1 if side == "left" else 1)
        seg = 55
        el = (sh[0] + dx * seg, sh[1] + dy * seg)
        # second segment continues, but with elbow flexion if requested
        flex = math.radians(180.0 - elbow_deg)
        dx2 = dx * math.cos(flex) - dy * math.sin(flex)
        dy2 = dx * math.sin(flex) + dy * math.cos(flex)
        wr = (el[0] + dx2 * seg, el[1] + dy2 * seg)
        return el, wr

    le, lw = arm(ls, "left", left_pitch, left_elbow_deg)
    re, rw = arm(rs, "right", right_pitch, right_elbow_deg)
    return {
        "nose": kp(cx, cy - 150),
        "left_shoulder": kp(*ls), "right_shoulder": kp(*rs),
        "left_hip": kp(*lh), "right_hip": kp(*rh),
        "left_elbow": kp(*le), "right_elbow": kp(*re),
        "left_wrist": kp(*lw), "right_wrist": kp(*rw),
        "left_ankle": kp(cx - 30, cy + 210), "right_ankle": kp(cx + 30, cy + 210),
    }


class TposeEvalTest(unittest.TestCase):
    def test_perfect_tpose_ok(self):
        r = tpose_eval.evaluate(make_tpose())
        self.assertTrue(r["ok"], r["hints"])
        self.assertEqual(r["hints"], [])
        self.assertLess(r["residuals"]["shoulder_dy_ratio"], 0.02)

    def test_uneven_shoulders_is_flagged(self):
        r = tpose_eval.evaluate(make_tpose(shoulder_dy=40))
        self.assertFalse(r["ok"])
        self.assertTrue(any("肩" in h for h in r["hints"]), r["hints"])

    def test_bent_elbow_is_flagged(self):
        r = tpose_eval.evaluate(make_tpose(left_elbow_deg=140))
        self.assertFalse(r["ok"])
        self.assertTrue(any("伸直" in h for h in r["hints"]), r["hints"])

    def test_arm_not_level_is_flagged(self):
        r = tpose_eval.evaluate(make_tpose(left_pitch=30))
        self.assertFalse(r["ok"])
        self.assertTrue(any("放平" in h for h in r["hints"]), r["hints"])

    def test_missing_wrist_is_not_observable(self):
        k = make_tpose()
        k["left_wrist"] = kp(0, 0, s=0.05)
        r = tpose_eval.evaluate(k)
        self.assertFalse(r["observable"])
        self.assertFalse(r["ok"])
        self.assertTrue(r["hints"])

    def test_too_close_is_not_observable(self):
        k = make_tpose()
        k["left_shoulder"] = kp(319, 240)
        k["right_shoulder"] = kp(321, 240)
        r = tpose_eval.evaluate(k)
        self.assertFalse(r["observable"])

    def test_hints_are_short_and_speakable(self):
        r = tpose_eval.evaluate(make_tpose(shoulder_dy=40, left_elbow_deg=140))
        for h in r["hints"]:
            self.assertLessEqual(len(h), 12)
            self.assertNotIn("停", h)      # R10: TTS 禁词
            self.assertNotIn("别动", h)


if __name__ == "__main__":
    unittest.main()
