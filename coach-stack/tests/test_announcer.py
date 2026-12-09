#!/usr/bin/env python3
"""播报桥离线测试：分级、去重、最小间隔、禁词、降级。

不需要模型、麦克风或扬声器；Speaker 用假对象，时间用可拨动的 FakeClock。

运行（仓库根目录）：
    python -m unittest tests.test_announcer -v
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from voice import levels
from voice.announcer import Announcer
from voice.tts_say import find_forbidden


class FakeClock:
    """可拨动的时间源，替代 time.monotonic。"""

    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, delta):
        self.t += float(delta)
        return self.t


class FakeSpeaker:
    """只实现 say(text) -> dict；记录每句真正送进 TTS 的文本。"""

    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def say(self, text, interruptible=True):
        self.calls.append(text)
        if isinstance(self.result, Exception):
            raise self.result
        if self.result is not None:
            return dict(self.result)
        return {"ok": True, "error": None, "text": text,
                "phrases": [text], "truncated": False, "played_ms": 1.0}


class AnnouncerTestBase(unittest.TestCase):
    def make(self, level=1, speaker=None, **cfg_kwargs):
        self.clock = FakeClock()
        self.speaker = speaker if speaker is not None else FakeSpeaker()
        cfg = levels.AnnounceConfig(max_level=level, **cfg_kwargs)
        self.ann = Announcer(self.speaker, cfg=cfg, clock=self.clock)
        return self.ann, self.speaker, self.clock


class TestLevelsAndConfig(AnnouncerTestBase):
    def test_config_defaults_are_centralized(self):
        cfg = levels.AnnounceConfig()
        self.assertEqual(cfg.max_level, levels.L0_SILENT)
        self.assertEqual(cfg.min_gap_s, 4.0)
        self.assertEqual(cfg.max_sentences, 2)
        self.assertEqual(cfg.max_chars, 14)
        self.assertEqual(cfg.dedup_window_s, 30.0)
        self.assertEqual(cfg.forbidden_words, ("停", "别动", "等一下"))

    def test_level_names_cover_zero_to_three(self):
        self.assertEqual(set(levels.LEVEL_NAMES), {0, 1, 2, 3})
        self.assertEqual(levels.LEVEL_NAMES[levels.L2_HINT], "L2-hint")

    def test_default_rules_never_contain_forbidden_words(self):
        """话术模板是禁词的长期入口，模板本身就不该写进去（R10 前置）。"""
        for kind, rule in levels.DEFAULT_RULES.items():
            texts = [rule.template] + [t for _, t in rule.variants.values()]
            for text in texts:
                sample = text.replace("{joint}", "左臂").replace(
                    "{text}", "膝盖再打开一点")
                self.assertEqual(find_forbidden(sample), [],
                                 "%s 的话术含禁词: %s" % (kind, sample))


class TestGrading(AnnouncerTestBase):
    def test_l0_is_silent_by_default(self):
        ann, speaker, _ = self.make(level=levels.L0_SILENT)
        result = ann.speak_event({"kind": "person_detected"})
        self.assertEqual(result["action"], "skip")
        self.assertEqual(result["skipped_by"], "silent")
        self.assertEqual(speaker.calls, [])

    def test_l1_speaks_status_phrase(self):
        ann, speaker, _ = self.make(level=levels.L1_STATUS)
        result = ann.speak_event({"kind": "person_detected"})
        self.assertEqual(result["action"], "speak")
        self.assertEqual(result["level"], levels.L1_STATUS)
        self.assertEqual(result["text"], "找到你了")
        self.assertEqual(speaker.calls, ["找到你了"])

    def test_l2_hint_needs_level_two(self):
        ann, speaker, _ = self.make(level=levels.L1_STATUS)
        event = {"kind": "hint_decided", "text": "膝盖再打开一点。",
                 "at_rep_boundary": True}
        result = ann.speak_event(event)
        self.assertEqual(result["skipped_by"], "level_off")
        self.assertEqual(speaker.calls, [])

        ann2, speaker2, _ = self.make(level=levels.L2_HINT)
        result2 = ann2.speak_event(event)
        self.assertEqual(result2["action"], "speak")
        self.assertEqual(speaker2.calls, ["膝盖再打开一点。"])

    def test_l3_alert_needs_level_three(self):
        event = {"kind": "refuse", "skill": "point_at",
                 "reason": "gate", "gate": "estop"}
        ann, speaker, _ = self.make(level=levels.L2_HINT)
        self.assertEqual(ann.speak_event(event)["skipped_by"], "level_off")
        self.assertEqual(speaker.calls, [])

        ann3, speaker3, _ = self.make(level=levels.L3_ALERT)
        result = ann3.speak_event(event)
        self.assertEqual(result["action"], "speak")
        self.assertEqual(result["level"], levels.L3_ALERT)
        self.assertNotIn("停", speaker3.calls[0])

    def test_joint_focus_and_correction_phrases(self):
        ann, speaker, _ = self.make(level=levels.L1_STATUS)
        self.assertEqual(
            ann.speak_event({"kind": "joint_focus", "joint": "left_elbow"})["text"],
            "在看你左臂")
        self.clock.advance(5)
        result = ann.speak_event({"kind": "correction",
                                  "text": "抬肩不是抬胳膊"})
        self.assertEqual(result["text"], "刚才那句是抬肩不是抬胳膊")
        self.assertEqual(len(speaker.calls), 2)

    def test_view_lost_variants_and_person_lost_levels(self):
        ann, _, _ = self.make(level=levels.L1_STATUS)
        self.assertEqual(ann.speak_event({"kind": "view_lost"})["level"],
                         levels.L1_STATUS)
        self.clock.advance(5)
        self.assertEqual(
            ann.speak_event({"kind": "view_lost", "reason": "blur"})["text"],
            "画面有点糊，我换个位置")

        ann2, _, _ = self.make(level=levels.L2_HINT)
        lost = ann2.speak_event({"kind": "person_lost", "track_id": 7})
        self.assertEqual(lost["skipped_by"], "level_off")

        ann3, _, _ = self.make(level=levels.L3_ALERT)
        self.assertEqual(ann3.speak_event({"kind": "person_lost"})["level"],
                         levels.L3_ALERT)


class TestThrottle(AnnouncerTestBase):
    def test_hint_requires_rep_boundary(self):
        ann, speaker, _ = self.make(level=levels.L2_HINT)
        blocked = ann.speak_event({"kind": "hint_decided",
                                   "text": "膝盖再打开一点。",
                                   "at_rep_boundary": False})
        self.assertEqual(blocked["skipped_by"], "not_rep_boundary")
        self.assertEqual(speaker.calls, [])

        self.clock.advance(1)
        ok = ann.speak_event({"kind": "hint_decided",
                              "text": "膝盖再打开一点。",
                              "at_rep_boundary": True})
        self.assertEqual(ok["action"], "speak")

    def test_suppressed_hint_is_not_announced(self):
        ann, speaker, _ = self.make(level=levels.L2_HINT)
        result = ann.speak_event({"kind": "hint_decided",
                                  "text": "膝盖再打开一点。",
                                  "at_rep_boundary": True,
                                  "suppressed_by": "min_gap"})
        self.assertEqual(result["skipped_by"], "suppressed")
        self.assertEqual(speaker.calls, [])

    def test_min_gap_is_four_seconds(self):
        ann, speaker, clock = self.make(level=levels.L1_STATUS)
        self.assertEqual(ann.speak_event({"kind": "person_detected"})["action"],
                         "speak")

        clock.advance(3.9)
        early = ann.speak_event({"kind": "view_lost"})
        self.assertEqual(early["skipped_by"], "min_gap")
        self.assertEqual(len(speaker.calls), 1)

        clock.advance(0.1)          # 正好 4.0 s，允许出声
        late = ann.speak_event({"kind": "view_lost"})
        self.assertEqual(late["action"], "speak")
        self.assertEqual(len(speaker.calls), 2)

    def test_same_event_is_not_repeated(self):
        ann, speaker, clock = self.make(level=levels.L1_STATUS)
        event = {"kind": "person_detected", "seq": 1}
        ann.speak_event(event, now=0)

        clock.advance(10)
        again = ann.speak_event(event, now=10)      # 同 seq，跨过 4 s 仍去重
        self.assertEqual(again["skipped_by"], "duplicate")

        clock.advance(10)
        fresh = ann.speak_event({"kind": "person_detected", "seq": 2}, now=20)
        self.assertEqual(fresh["skipped_by"], "duplicate")   # 同一句话，窗口内

        clock.advance(20)                            # 40 s > 30 s 去重窗口
        later = ann.speak_event({"kind": "person_detected", "seq": 3}, now=40)
        self.assertEqual(later["action"], "speak")
        self.assertEqual(len(speaker.calls), 2)

    def test_same_key_with_new_text_is_still_duplicate(self):
        """key 代表“同一次播报意图”：话术变了也不该连播两次。"""
        ann, speaker, clock = self.make(level=levels.L1_STATUS)
        ann.speak_text("左肩再抬高一点", now=0, key="hint #1")
        clock.advance(10)
        result = ann.speak_text("左臂要伸直", now=10, key="hint #1")
        self.assertEqual(result["skipped_by"], "duplicate")
        self.assertEqual(len(speaker.calls), 1)

    def test_text_dedup_window_applies_without_event_id(self):
        """没有 seq/key 的事件（如手工构造的 arrived）按文本 + 窗口去重。"""
        ann, speaker, clock = self.make(level=levels.L1_STATUS)
        ann.speak_event({"kind": "arrived"}, now=0)
        clock.advance(10)
        self.assertEqual(
            ann.speak_event({"kind": "arrived"}, now=10)["skipped_by"],
            "duplicate")
        clock.advance(30)                            # 40 s > 30 s 窗口
        self.assertEqual(ann.speak_event({"kind": "arrived"}, now=40)["action"],
                         "speak")
        self.assertEqual(len(speaker.calls), 2)

    def test_dedup_window_none_means_forever(self):
        ann, speaker, clock = self.make(level=levels.L1_STATUS,
                                        dedup_window_s=None)
        ann.speak_event({"kind": "arrived"}, now=0)
        clock.advance(3600)
        result = ann.speak_event({"kind": "arrived"}, now=3600)
        self.assertEqual(result["skipped_by"], "duplicate")
        self.assertEqual(len(speaker.calls), 1)

    def test_at_most_two_sentences_and_fourteen_chars(self):
        ann, speaker, _ = self.make(level=levels.L2_HINT)
        text = "膝盖再打开一点。右肩再沉一点。眼睛看正前方。手肘不要锁死。"
        result = ann.speak_event({"kind": "hint_decided", "text": text,
                                  "at_rep_boundary": True})
        self.assertEqual(result["action"], "speak")
        self.assertLessEqual(len(result["phrases"]), 2)
        self.assertTrue(result["truncated"])
        for phrase in result["phrases"]:
            self.assertLessEqual(len(phrase), 14)
        self.assertEqual(speaker.calls, [result["text"]])

    def test_long_unpunctuated_text_is_hard_wrapped(self):
        ann, _, _ = self.make(level=levels.L1_STATUS)
        result = ann.speak_text("膝盖" * 10)
        self.assertEqual(result["action"], "speak")
        self.assertTrue(all(len(p) <= 14 for p in result["phrases"]))
        self.assertEqual(len(result["phrases"]), 2)


class TestForbiddenWords(AnnouncerTestBase):
    def test_forbidden_clause_is_filtered_not_merged(self):
        """禁词小句先剔掉；否则和相邻小句合并后会把正常话一起扔掉。"""
        ann, speaker, _ = self.make(level=levels.L2_HINT)
        result = ann.speak_event({"kind": "hint_decided",
                                  "text": "膝盖再打开一点。先停一下。",
                                  "at_rep_boundary": True})
        self.assertEqual(result["action"], "speak")
        self.assertEqual(result["text"], "膝盖再打开一点。")
        self.assertEqual(result["filtered"], ["先停一下。"])
        self.assertEqual(speaker.calls, ["膝盖再打开一点。"])

    def test_all_forbidden_text_is_skipped(self):
        for text in ("停一下。", "你先别动。", "等一下再说。"):
            ann, speaker, _ = self.make(level=levels.L1_STATUS)
            result = ann.speak_text(text, now=0)
            self.assertEqual(result["action"], "skip", text)
            self.assertEqual(result["skipped_by"], "forbidden_text", text)
            self.assertEqual(speaker.calls, [], text)


class TestDegrade(AnnouncerTestBase):
    def test_no_speaker_degrades_instead_of_raising(self):
        ann = Announcer(None, level=levels.L1_STATUS, clock=FakeClock())
        result = ann.speak_event({"kind": "person_detected"})
        self.assertEqual(result["action"], "skip")
        self.assertEqual(result["skipped_by"], "no_speaker")
        self.assertEqual(result["phrases"], ["找到你了"])

    def test_speaker_init_failed_is_reported(self):
        speaker = FakeSpeaker(result={"ok": False, "error": "init_failed",
                                      "detail": "缺少 TTS 模型文件"})
        ann, _, _ = self.make(level=levels.L1_STATUS, speaker=speaker)
        result = ann.speak_event({"kind": "person_detected"})
        self.assertEqual(result["action"], "skip")
        self.assertEqual(result["skipped_by"], "init_failed")
        self.assertEqual(result["say"]["error"], "init_failed")

    def test_speaker_exception_is_caught(self):
        speaker = FakeSpeaker(result=RuntimeError("device busy"))
        ann, _, _ = self.make(level=levels.L1_STATUS, speaker=speaker)
        result = ann.speak_event({"kind": "person_detected"})
        self.assertEqual(result["action"], "skip")
        self.assertEqual(result["skipped_by"], "speaker_error")
        self.assertIn("device busy", result["say"]["detail"])

    def test_unmapped_event_and_stop_request_are_silent(self):
        ann, speaker, _ = self.make(level=levels.L3_ALERT)
        self.assertEqual(ann.speak_event({"kind": "ep_start"})["skipped_by"],
                         "unmapped")
        self.assertEqual(ann.speak_event({"kind": "stop_request"})["skipped_by"],
                         "silent")
        self.assertEqual(speaker.calls, [])


class TestFollowAction(AnnouncerTestBase):
    def test_speak_action_reads_say_field(self):
        ann, speaker, _ = self.make(level=levels.L1_STATUS)
        action = {"chassis": {"lin": 0.0, "ang": 0.3}, "arm": None,
                  "say": "我换个位置看看", "reason": "active: step aside"}
        result = ann.speak_action(action)
        self.assertEqual(result["action"], "speak")
        self.assertEqual(speaker.calls, ["我换个位置看看"])

    def test_speak_action_without_say_is_skipped(self):
        ann, speaker, _ = self.make(level=levels.L1_STATUS)
        result = ann.speak_action({"chassis": {"lin": 0.0, "ang": 0.0},
                                   "say": None, "reason": "observing"})
        self.assertEqual(result["skipped_by"], "empty_text")
        self.assertEqual(speaker.calls, [])

    def test_speak_action_level_can_be_overridden(self):
        ann, _, _ = self.make(level=levels.L2_HINT)
        result = ann.speak_action({"say": "我看不清了", "level": levels.L3_ALERT})
        self.assertEqual(result["skipped_by"], "level_off")

    def test_speak_text_respects_level(self):
        ann, speaker, _ = self.make(level=levels.L0_SILENT)
        self.assertEqual(ann.speak_text("测试一句")["skipped_by"], "silent")
        ann.set_level(levels.L1_STATUS)
        self.assertEqual(ann.speak_text("测试一句")["action"], "speak")
        self.assertEqual(speaker.calls, ["测试一句"])


if __name__ == "__main__":
    unittest.main()
