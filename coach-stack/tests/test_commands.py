#!/usr/bin/env python3
"""口令解析器离线测试：不加载模型、不联网、不碰音频设备。

运行（仓库根目录）：
    python -m unittest tests.test_commands -v
    python -m unittest
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from voice import config
from voice.commands import (INTENTS, CommandParser, parse, parse_command,
                            review)

REQUIRED_KEYS = {"intent", "slot", "confidence", "skill", "args", "say",
                 "requires_motion"}

MOTION_SAY = ("好的，向后退 20 厘米。", "好的，向前走 20 厘米。",
              "好的，机械臂抬 8 度，慢慢来。")


class TestIntentCoverage(unittest.TestCase):
    """逐条覆盖任务表里的每类口令。"""

    def test_structure_of_every_result(self):
        for text in ("退后一点", "停下", "指向我的膝盖", "看我的左肘",
                     "我做得对吗", "为什么", "今天天气怎么样"):
            result = parse(text)
            self.assertTrue(REQUIRED_KEYS.issubset(result.keys()), text)
            self.assertIn(result["intent"], INTENTS)
            self.assertIsInstance(result["slot"], dict)
            self.assertTrue(0.0 <= result["confidence"] <= 1.0)
            self.assertIsInstance(result["say"], str)
            self.assertIsInstance(result["requires_motion"], bool)
            self.assertIn("ok", parse_command(text))

    def test_backward_synonyms(self):
        for text in ("退后一点", "后退", "往后退"):
            result = parse_command(text)
            self.assertTrue(result["ok"], text)
            self.assertEqual(result["intent"], "drive_backward")
            self.assertEqual(result["skill"], "drive_distance")
            self.assertLess(result["args"]["distance_m"], 0)
            self.assertTrue(result["requires_motion"])

    def test_backward_default_and_fuzzy_distance(self):
        self.assertAlmostEqual(parse_command("后退")["args"]["distance_m"], -0.2)
        fuzzy = parse_command("再往后一点点")
        self.assertEqual(fuzzy["intent"], "drive_backward")
        self.assertAlmostEqual(fuzzy["args"]["distance_m"], -0.1)

    def test_forward_synonyms(self):
        for text in ("向前一点", "往前走"):
            result = parse_command(text)
            self.assertTrue(result["ok"], text)
            self.assertEqual(result["intent"], "drive_forward")
            self.assertGreater(result["args"]["distance_m"], 0)

    def test_approach(self):
        result = parse_command("靠近一点")
        self.assertEqual(result["intent"], "drive_approach")
        self.assertEqual(result["skill"], "drive_distance")
        self.assertGreater(result["args"]["distance_m"], 0)
        # 只说“靠近”没有量词时用 0.15 的默认步长
        self.assertAlmostEqual(parse_command("靠近")["args"]["distance_m"], 0.15)

    def test_explicit_distance_is_clamped_to_skill_limit(self):
        result = parse_command("向后退0.4米")
        self.assertTrue(result["ok"])
        self.assertAlmostEqual(result["slot"]["requested_distance_m"], -0.4)
        self.assertTrue(result["slot"]["clamped"])
        self.assertAlmostEqual(result["args"]["distance_m"], -0.25)

        cn = parse_command("退后三十厘米")
        self.assertTrue(cn["ok"])
        self.assertAlmostEqual(cn["slot"]["requested_distance_m"], -0.3)
        self.assertAlmostEqual(cn["args"]["distance_m"], -0.25)

    def test_stop_words(self):
        for text in ("停下", "停", "别动", "等一下", "站住"):
            result = parse_command(text)
            self.assertEqual(result["intent"], "stop", text)
            self.assertEqual(result["skill"], "drive_stop")
            self.assertFalse(result["requires_motion"], text)
            self.assertEqual(result["args"], {})
            self.assertFalse(result["safety"]["requires_ticket"])

    def test_stop_has_priority_over_other_intents(self):
        result = parse_command("别动，等一下再退后")
        self.assertEqual(result["intent"], "stop")
        self.assertFalse(result["requires_motion"])

        result = parse_command("先停一下，然后向前走")
        self.assertEqual(result["intent"], "stop")

    def test_arm_raise(self):
        default = parse_command("机械臂举起来")
        self.assertEqual(default["intent"], "arm_raise")
        self.assertEqual(default["skill"], "move_joint")
        self.assertGreater(default["args"]["delta_deg"], 0)
        self.assertEqual(default["args"]["joint"], 1)
        self.assertTrue(default["requires_motion"])

        left = parse_command("把左臂抬起来")
        self.assertEqual(left["intent"], "arm_raise")
        self.assertEqual(left["slot"]["side"], "left")
        self.assertEqual(left["args"]["arm"], 0)

    def test_arm_lower(self):
        result = parse_command("放下来")
        self.assertEqual(result["intent"], "arm_lower")
        self.assertEqual(result["skill"], "move_joint")
        self.assertLess(result["args"]["delta_deg"], 0)

        right = parse_command("把右手放下来")
        self.assertEqual(right["intent"], "arm_lower")
        self.assertEqual(right["args"]["arm"], 1)

    def test_point_target_knee(self):
        result = parse_command("指向我的膝盖")
        self.assertTrue(result["ok"])
        self.assertEqual(result["intent"], "point_target")
        self.assertEqual(result["skill"], "point_target")
        self.assertEqual(result["slot"]["body_part"], "knee")
        self.assertEqual(result["args"]["target_body_part"], "knee")
        self.assertTrue(result["requires_motion"])
        self.assertTrue(result["safety"]["plan_only"])

    def test_point_target_right_shoulder(self):
        result = parse_command("指一下我的右肩")
        self.assertEqual(result["intent"], "point_target")
        self.assertEqual(result["slot"]["joint"], "right_shoulder")
        self.assertEqual(result["args"]["arm"], "right")

    def test_look_at_joint(self):
        result = parse_command("看我的左肘")
        self.assertTrue(result["ok"])
        self.assertEqual(result["intent"], "look_at_joint")
        self.assertEqual(result["skill"], "person_pose")
        self.assertEqual(result["slot"]["joint"], "left_elbow")
        self.assertFalse(result["requires_motion"])
        self.assertIsNone(result["safety"])

        knee = parse_command("看一下我的右膝")
        self.assertEqual(knee["intent"], "look_at_joint")
        self.assertEqual(knee["slot"]["joint"], "right_knee")

    def test_pose_claim(self):
        tpose = parse_command("我在做 T-Pose")
        self.assertEqual(tpose["intent"], "pose_claim")
        self.assertEqual(tpose["skill"], "posture_eval")
        self.assertEqual(tpose["slot"]["pose"], "t_pose")

        squat = parse_command("我在深蹲")
        self.assertEqual(squat["intent"], "pose_claim")
        self.assertEqual(squat["slot"]["pose"], "squat")

    def test_ask_feedback(self):
        for text in ("我做得对吗", "这个动作对不对"):
            result = parse_command(text)
            self.assertEqual(result["intent"], "ask_feedback", text)
            self.assertEqual(result["skill"], "posture_eval")
            self.assertFalse(result["requires_motion"])

    def test_ask_why(self):
        result = parse_command("为什么")
        self.assertEqual(result["intent"], "ask_why")
        self.assertIsNone(result["skill"])
        self.assertFalse(result["requires_motion"])

    def test_unknown_fallback(self):
        result = parse_command("今天天气怎么样")
        self.assertEqual(result["intent"], "unknown")
        self.assertIsNone(result["skill"])
        self.assertEqual(result["args"], {})
        self.assertFalse(result["requires_motion"])
        self.assertLess(result["confidence"], 0.5)
        self.assertTrue(result["ok"])

        empty = parse_command("")
        self.assertEqual(empty["intent"], "unknown")
        self.assertIsNone(empty["skill"])


class TestSafetyReview(unittest.TestCase):
    """安全闸门：距离、接触、未知运动词、缺失约束。"""

    def test_distance_too_large_is_rejected(self):
        for text in ("退后一米", "向前1米", "向前两米"):
            result = parse_command(text)
            self.assertFalse(result["ok"], text)
            self.assertEqual(result["reason"], "distance_too_large")
            self.assertIsNone(result["skill"])
            self.assertEqual(result["args"], {})
            self.assertFalse(result["requires_motion"])
            self.assertEqual(result["requested_skill"], "drive_distance")

    def test_contact_commands_are_rejected(self):
        for text in ("抓住我的手", "拉我一把", "扶着我的胳膊"):
            result = parse_command(text)
            self.assertFalse(result["ok"], text)
            self.assertEqual(result["reason"], "contact_with_human")
            self.assertIsNone(result["skill"])

    def test_pointing_to_hand_is_not_contact(self):
        result = parse_command("指向我的右手")
        self.assertTrue(result["ok"])
        self.assertEqual(result["intent"], "point_target")
        self.assertEqual(result["slot"]["body_part"], "hand")

    def test_unknown_motion_word_is_rejected(self):
        result = parse_command("往前跑")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "unknown_motion_word")
        self.assertEqual(result["slot"]["unknown_motion"], "跑")
        self.assertIsNone(result["skill"])

        for text in ("转圈", "跳起来", "往后飞"):
            self.assertEqual(parse_command(text)["reason"],
                             "unknown_motion_word", text)

    def test_missing_safety_is_rejected(self):
        parsed = parse("后退")
        parsed["safety"] = None
        result = review(parsed)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "missing_safety")

    def test_missing_skill_is_rejected(self):
        parsed = parse("后退")
        parsed["skill"] = None
        result = review(parsed)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "missing_skill")

    def test_motion_intents_carry_safety(self):
        for text in ("后退", "向前", "靠近", "机械臂举起来", "放下来",
                     "指向我的膝盖"):
            result = parse_command(text)
            self.assertTrue(result["requires_motion"], text)
            safety = result["safety"]
            self.assertIsInstance(safety, dict, text)
            self.assertIn("max_step_m", safety)
            self.assertTrue(safety["requires_operator"], text)
            self.assertTrue(safety["requires_ticket"], text)
            self.assertAlmostEqual(safety["bubble_m"], 0.6)

    def test_rejection_say_is_polite_and_clean(self):
        for text in ("退后一米", "抓住我的手", "往前跑"):
            result = parse_command(text)
            self.assertFalse(result["ok"], text)
            self.assertTrue(result["say"])
            for word in config.FORBIDDEN_WORDS:
                self.assertNotIn(word, result["say"], (text, word))

    def test_all_say_texts_avoid_forbidden_words(self):
        corpus = (
            "退后一点", "后退", "往后退", "向前一点", "往前走", "靠近一点",
            "停下", "停", "别动", "机械臂举起来", "把左臂抬起来", "放下来",
            "指向我的膝盖", "指一下我的右肩", "看我的左肘", "我在做 T-Pose",
            "我在深蹲", "我做得对吗", "这个动作对不对", "为什么",
            "再往后一点点", "退后一米", "抓住我的手", "往前跑",
            "今天天气怎么样", "",
        )
        for text in corpus:
            say = parse_command(text)["say"]
            for word in config.FORBIDDEN_WORDS:
                self.assertNotIn(word, say, (text, word))

    def test_parser_instance_api(self):
        parser = CommandParser()
        parsed = parser.parse("后退")
        self.assertEqual(parsed["intent"], "drive_backward")
        self.assertEqual(parser.review(parsed)["ok"], True)
        self.assertTrue(parser.parse_command("后退")["ok"])


if __name__ == "__main__":
    unittest.main()
