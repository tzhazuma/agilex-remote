"""宠物狗跟随的距离/方位估计（纯逻辑，不碰机器人）。"""
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import follow_dog as FD  # noqa: E402


class DistanceEstimatorTest(unittest.TestCase):
    def test_first_frame_uses_the_nominal_scale(self):
        est = FD.DistanceEstimator(real_height_m=1.70, f_px_per_m=380.0)
        d = est.update(323.0)          # 380*1.7/323 = 2.0 m
        self.assertAlmostEqual(d, 2.0, places=2)

    def test_exact_solution_after_a_step(self):
        est = FD.DistanceEstimator(real_height_m=1.70, f_px_per_m=380.0)
        h0 = 323.0                      # 2.00 m
        est.update(h0)
        d0 = 2.0
        moved = 0.25
        h1 = h0 * d0 / (d0 - moved)     # 走到 1.75 m 时的像高
        d1 = est.update(h1, moved)
        self.assertAlmostEqual(d1, 1.75, places=2)
        self.assertEqual(est.samples, 1)

    def test_estimate_refines_the_scale(self):
        # 名义尺度故意给错（300 而不是 380），走一步之后应该自己收敛回真值
        est = FD.DistanceEstimator(real_height_m=1.70, f_px_per_m=300.0)
        h0 = 323.0
        d0 = est.update(h0)              # 初值距离（偏近）
        moved = 0.25
        h1 = h0 * d0 / (d0 - moved)      # 走 0.25 m 后的真实像高
        d1 = est.update(h1, moved)
        self.assertAlmostEqual(d1, d0 - moved, places=2)
        # 真值 f = 1.75 * h1 / 1.70
        self.assertAlmostEqual(est.f, (d0 - moved) * h1 / 1.70, delta=1.0)
        self.assertGreater(est.f, 300.0)

    def test_no_distance_without_pixels(self):
        est = FD.DistanceEstimator()
        self.assertIsNone(est.update(None))

    def test_azimuth_is_zero_when_centred_and_positive_on_the_right(self):
        est = FD.DistanceEstimator(f_px_per_m=380.0)
        self.assertAlmostEqual(est.azimuth_deg(640.0), 0.0, places=6)
        cx = 640.0 + 380.0 * math.tan(math.radians(30.0))
        self.assertAlmostEqual(est.azimuth_deg(cx), 30.0, places=3)


class PersonPixelsTest(unittest.TestCase):
    def test_box_is_used_when_there_are_no_keypoints(self):
        people = [{"score": 0.9, "box": [100, 200, 200, 500], "keypoints": {}}]
        h, cx, kps = FD.person_pixels(people)
        self.assertAlmostEqual(h, 300.0)
        self.assertAlmostEqual(cx, 150.0)

    def test_keypoint_height_wins_over_the_box(self):
        kps = {"nose": {"x": 300, "y": 100, "score": 0.9},
               "left_ankle": {"x": 280, "y": 400, "score": 0.9},
               "right_ankle": {"x": 320, "y": 400, "score": 0.9}}
        people = [{"score": 0.9, "box": [100, 200, 200, 500], "keypoints": kps}]
        h, cx, _ = FD.person_pixels(people)
        self.assertAlmostEqual(h, 300.0)     # 400 - 100
        self.assertAlmostEqual(cx, 150.0)

    def test_low_confidence_keypoints_are_ignored(self):
        kps = {"nose": {"x": 300, "y": 100, "score": 0.1},
               "left_ankle": {"x": 280, "y": 400, "score": 0.9},
               "right_ankle": {"x": 320, "y": 400, "score": 0.9}}
        people = [{"score": 0.9, "box": [100, 200, 200, 500], "keypoints": kps}]
        h, _, _ = FD.person_pixels(people)
        self.assertAlmostEqual(h, 300.0)     # 回退到框高

    def test_no_people(self):
        self.assertEqual(FD.person_pixels([]), (None, None, None))


if __name__ == "__main__":
    unittest.main()
