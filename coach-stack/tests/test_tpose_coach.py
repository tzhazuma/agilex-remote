"""T 字型教练的选句逻辑（纯函数，不碰相机/扬声器/底盘）。"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "s3_ar"))

import tpose_coach as TC  # noqa: E402


def metric(side, deg, crosses=False):
    return {"metric": "arm_elevation_vs_shoulder_deg", "side": side,
            "signed_elevation_deg": deg, "value": abs(deg),
            "arm_crosses_body": crosses}


class CoachPhraseTest(unittest.TestCase):
    def test_level_arms_get_the_praise_phrase(self):
        phrase, why = TC.choose_phrase({"left": {"deg": -3.0}, "right": {"deg": 4.0}})
        self.assertEqual(phrase, TC.LEVEL_PHRASE)
        self.assertEqual(why, "level")

    def test_arm_below_the_line_should_be_raised(self):
        phrase, why = TC.choose_phrase({"left": {"deg": -25.0}, "right": {"deg": 2.0}})
        self.assertEqual(phrase, "左臂再抬高一点")
        self.assertIn("left", why)

    def test_arm_above_the_line_should_be_lowered(self):
        phrase, _ = TC.choose_phrase({"left": {"deg": -2.0}, "right": {"deg": 18.0}})
        self.assertEqual(phrase, "右臂再放低一点")

    def test_the_worse_arm_wins(self):
        phrase, _ = TC.choose_phrase({"left": {"deg": -12.0}, "right": {"deg": -30.0}})
        self.assertEqual(phrase, "右臂再抬高一点")

    def test_arm_across_the_body_asks_to_open_outwards(self):
        phrase, why = TC.choose_phrase({"left": {"deg": -120.0, "crosses_body": True},
                                         "right": {"deg": -10.0}})
        self.assertEqual(phrase, "左臂向外展开一点")
        self.assertIn("crosses", why)

    def test_missing_arms_say_nothing(self):
        phrase, why = TC.choose_phrase({})
        self.assertIsNone(phrase)
        self.assertIn("no usable", why)

    def test_metrics_are_parsed_into_arms(self):
        arms = TC.arms_from_metrics([
            metric("left", -12.5),
            metric("right", 20.0, crosses=True),
            {"metric": "shoulder_tilt_asymmetry", "value": 0.1},
        ])
        self.assertEqual(arms["left"]["deg"], -12.5)
        self.assertFalse(arms["left"]["crosses_body"])
        self.assertEqual(arms["right"]["deg"], 20.0)
        self.assertTrue(arms["right"]["crosses_body"])
        self.assertEqual(len(arms), 2)


if __name__ == "__main__":
    unittest.main()
