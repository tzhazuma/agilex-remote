#!/usr/bin/env python3
"""语音链离线测试：不加载任何模型、不打开麦克风/扬声器。

运行（仓库根目录）：
    python -m unittest
    python -m unittest tests.test_voice_offline -v
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from voice import config
from voice.coach_voice import CoachRules, VoiceCoach
from voice.kws_gate import EchoGuard, StopGate
from voice.trace_hooks import TraceHooks
from voice.tts_say import (Speaker, TriggerWordError, _split,
                           assert_no_trigger, find_forbidden)


class FakeClock:
    """可拨动的时间源，替代 time.monotonic。"""

    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t

    def advance(self, delta):
        self.t += float(delta)
        return self.t


class TestConfig(unittest.TestCase):
    def test_defaults_are_centralized(self):
        cfg = config.VoiceConfig(model_dir="C:/tmp/voice-models")
        self.assertEqual(cfg.endpoint_silence, 1.0)
        self.assertEqual(cfg.kws_threshold, 0.25)
        self.assertEqual(cfg.min_gap_between_hints, 4.0)
        self.assertEqual(cfg.stop_latency_budget_ms, 300)
        self.assertEqual(cfg.echo_guard_ms, 250)
        self.assertEqual(cfg.near_field_ratio, 0.6)
        self.assertEqual(cfg.forbidden_words, ("停", "别动", "等一下"))
        self.assertEqual(cfg.max_chars_per_sentence, 14)
        self.assertEqual(cfg.max_sentences_per_hint, 2)

    def test_env_override_and_model_paths(self):
        with mock.patch.dict(os.environ, {"VOICE_MODEL_DIR": "X:/voice-models"}):
            self.assertEqual(config.resolve_model_dir(),
                             os.path.abspath("X:/voice-models"))
            cfg = config.VoiceConfig()
            self.assertEqual(cfg.model_dir,
                             os.path.abspath("X:/voice-models"))
            self.assertTrue(cfg.paths["asr_encoder"].endswith(".onnx"))
            self.assertTrue(cfg.paths["tts_acoustic"].endswith(".onnx"))
            self.assertTrue(cfg.paths["kws_keywords"].endswith("keywords.txt"))

    def test_explicit_model_dir_beats_env(self):
        with mock.patch.dict(os.environ, {"VOICE_MODEL_DIR": "X:/from-env"}):
            cfg = config.VoiceConfig(model_dir="Y:/explicit")
            self.assertEqual(cfg.model_dir, os.path.abspath("Y:/explicit"))

    def test_unknown_override_rejected(self):
        with self.assertRaises(ValueError):
            config.VoiceConfig(no_such_threshold=1)


class TestSplit(unittest.TestCase):
    def test_short_sentences_kept(self):
        self.assertEqual(_split("膝盖再打开一点。然后慢慢蹲下去。"),
                         ["膝盖再打开一点。", "然后慢慢蹲下去。"])
        # 两个短句合计 <=14 字时按设计合并成一个小句（中止粒度内尽量少切）
        self.assertEqual(_split("膝盖再打开一点。再来三个。"),
                         ["膝盖再打开一点。再来三个。"])

    def test_every_phrase_at_most_14_chars(self):
        text = "髋部往下沉，保持背部挺直不要塌腰，然后慢慢起身，再来一次。"
        phrases = _split(text, 14)
        self.assertTrue(phrases)
        for phrase in phrases:
            self.assertLessEqual(len(phrase), 14, phrase)
        self.assertEqual("".join(phrases).replace(" ", ""), text)

    def test_long_part_is_hard_wrapped(self):
        phrases = _split("一二三四五六七八九十甲乙丙丁戊己", 14)
        self.assertEqual(len(phrases), 2)
        self.assertEqual(len(phrases[0]), 14)

    def test_empty_text(self):
        self.assertEqual(_split(""), [])
        self.assertEqual(_split(None), [])
        self.assertEqual(_split("   "), [])


class TestForbiddenWords(unittest.TestCase):
    def test_find_forbidden(self):
        self.assertEqual(find_forbidden("保持住，慢慢来"), [])
        self.assertEqual(find_forbidden("停一下"), ["停"])
        self.assertEqual(find_forbidden("别动，等一下"), ["别动", "等一下"])

    def test_assert_no_trigger(self):
        assert_no_trigger("膝盖再打开一点")
        with self.assertRaises(TriggerWordError):
            assert_no_trigger("先别动")

    def test_speaker_refuses_without_loading_model(self):
        """禁词必须在任何模型/音频初始化之前被拦下。"""
        speaker = Speaker(config.VoiceConfig(model_dir="Z:/not-installed"))
        ret = speaker.say("停一下")
        self.assertFalse(ret["ok"])
        self.assertEqual(ret["error"], "forbidden_text")
        self.assertIn("停", ret["hits"])

    def test_speaker_refuses_without_model_for_clean_text(self):
        speaker = Speaker(config.VoiceConfig(model_dir="Z:/not-installed"))
        ret = speaker.say("膝盖再打开一点。")
        self.assertFalse(ret["ok"])
        self.assertEqual(ret["error"], "init_failed")


class TestHintRules(unittest.TestCase):
    def setUp(self):
        self.rules = CoachRules()

    def test_rep_boundary_speaks(self):
        d = self.rules.decide_hint(True, text="膝盖再打开一点",
                                   rep_index=1, now=100.0)
        self.assertEqual(d["action"], "speak")
        self.assertEqual(d["phrases"], ["膝盖再打开一点"])
        self.assertTrue(d["trimmed"] is False)

    def test_non_boundary_suppressed(self):
        d = self.rules.decide_hint(False, text="膝盖再打开一点",
                                   rep_index=1, now=100.0)
        self.assertEqual(d["action"], "suppress")
        self.assertEqual(d["suppressed_by"], "not_rep_boundary")

    def test_min_gap_between_hints(self):
        self.rules.decide_hint(True, text="慢一点", rep_index=1, now=100.0)
        d = self.rules.decide_hint(True, text="慢一点", rep_index=2, now=103.9)
        self.assertEqual(d["suppressed_by"], "min_gap")
        d = self.rules.decide_hint(True, text="慢一点", rep_index=2, now=104.0)
        self.assertEqual(d["action"], "speak")

    def test_same_rep_suppressed(self):
        self.rules.decide_hint(True, text="慢一点", rep_index=3, now=100.0)
        d = self.rules.decide_hint(True, text="慢一点", rep_index=3, now=200.0)
        self.assertEqual(d["suppressed_by"], "same_rep")

    def test_at_most_two_sentences(self):
        d = self.rules.decide_hint(True, text="先站稳膝盖别内扣。再慢慢往下蹲下。然后慢慢站起来。",
                                   rep_index=1, now=100.0)
        self.assertEqual(d["action"], "speak")
        self.assertEqual(len(d["phrases"]), 2)
        self.assertTrue(d["trimmed"])

    def test_forbidden_text_never_spoken(self):
        d = self.rules.decide_hint(True, text="先别动", rep_index=1, now=100.0)
        self.assertEqual(d["action"], "suppress")
        self.assertEqual(d["suppressed_by"], "forbidden_text")

    def test_stop_freezes_future_hints(self):
        self.rules.decide_stop("停")
        d = self.rules.decide_hint(True, text="慢一点", rep_index=1, now=100.0)
        self.assertEqual(d["suppressed_by"], "frozen")

    def test_announce_prefix(self):
        d = self.rules.decide_hint(True, text="膝盖打开", rep_index=1,
                                   now=100.0, announce=True)
        self.assertEqual(d["action"], "speak")
        self.assertTrue(d["text"].startswith(self.rules.cfg.announce_prefix))

    def test_utterance_complete_r1(self):
        self.assertFalse(self.rules.utterance_complete(0.7, "膝盖打开"))
        self.assertFalse(self.rules.utterance_complete(1.2, "然后"))
        self.assertFalse(self.rules.utterance_complete(1.5, "然后"))
        self.assertFalse(self.rules.utterance_complete(1.5, "   "))
        self.assertTrue(self.rules.utterance_complete(1.5, "膝盖打开"))


class TestUserSpeechRules(unittest.TestCase):
    def setUp(self):
        self.rules = CoachRules()

    def test_stop_has_highest_priority(self):
        d = self.rules.decide_user_speech("停，别练了", attribution="student")
        self.assertEqual(d["action"], "stop")
        self.assertTrue(d["abort"])
        self.assertTrue(d["freeze"])
        self.assertEqual(d["priority"], "max")
        self.assertTrue(self.rules.frozen)

    def test_stop_word_budui(self):
        d = self.rules.decide_user_speech("不对", attribution="student")
        self.assertEqual(d["action"], "stop")

    def test_backchannel_only_updates_presence(self):
        self.rules.decide_hint(True, text="慢一点", rep_index=1, now=100.0)
        d = self.rules.decide_user_speech("嗯", attribution="student", now=101.0)
        self.assertEqual(d["action"], "presence")
        self.assertTrue(self.rules.presence["attentive"])
        self.assertEqual(self.rules.last_hint_ts, 100.0)
        # 附和没有重置 4 s 间隔
        d2 = self.rules.decide_hint(True, text="慢一点", rep_index=2, now=102.0)
        self.assertEqual(d2["suppressed_by"], "min_gap")

    def test_bystander_ignored_by_default(self):
        d = self.rules.decide_user_speech("对", attribution="bystander",
                                          near_field_ratio=0.9)
        self.assertEqual(d["action"], "ignore")
        self.assertEqual(d["suppressed_by"], "bystander_not_addressed")

    def test_addressed_bystander_near_field_responds(self):
        d = self.rules.decide_user_speech("机器人，帮我看看", attribution="bystander",
                                          near_field_ratio=0.8)
        self.assertEqual(d["action"], "respond")

    def test_addressed_bystander_far_field_ignored(self):
        d = self.rules.decide_user_speech("教练，她做得对吗", attribution="bystander",
                                          near_field_ratio=0.3)
        self.assertEqual(d["action"], "ignore")
        self.assertEqual(d["suppressed_by"], "far_field")

    def test_addressed_bystander_unknown_energy_ignored(self):
        d = self.rules.decide_user_speech("机器人你听见了吗", attribution="bystander",
                                          near_field_ratio=None)
        self.assertEqual(d["suppressed_by"], "near_field_unknown")

    def test_unknown_attribution_ignored_r9(self):
        d = self.rules.decide_user_speech("帮我一下", attribution="unknown")
        self.assertEqual(d["action"], "ignore")
        self.assertEqual(d["suppressed_by"], "unattributed_speech")

    def test_student_talk_yields_but_does_not_freeze(self):
        d = self.rules.decide_user_speech("这个动作怎么做", attribution="student")
        self.assertEqual(d["action"], "yield")
        self.assertTrue(d["abort_audio"])
        self.assertFalse(d["freeze"])
        self.assertFalse(self.rules.frozen)


class TestEchoGuard(unittest.TestCase):
    def test_250ms_window(self):
        clock = FakeClock(10.0)
        guard = EchoGuard(250, clock=clock)
        self.assertTrue(guard.allow())
        guard.mute()
        self.assertFalse(guard.allow(10.0))
        self.assertFalse(guard.allow(10.249))
        self.assertTrue(guard.allow(10.25))
        self.assertTrue(guard.allow(10.5))

    def test_mute_extends_but_never_shortens(self):
        clock = FakeClock(10.0)
        guard = EchoGuard(250, clock=clock)
        guard.mute()
        clock.advance(0.1)
        guard.mute(0.2)
        self.assertFalse(guard.allow(10.299))
        self.assertTrue(guard.allow(10.3))
        guard.mute(0.01)          # 不应缩短已有窗口
        self.assertFalse(guard.allow(10.29))
        self.assertTrue(guard.allow(10.3))

    def test_stop_gate_drops_hits_inside_window(self):
        clock = FakeClock(10.0)
        guard = EchoGuard(250, clock=clock)
        stops = []
        gate = StopGate(stops.append, clock=clock, echo_guard=guard)
        guard.mute()
        self.assertFalse(gate._handle("停", ts=10.05))
        self.assertEqual(stops, [])
        self.assertEqual(gate.echo_dropped, 1)
        self.assertFalse(gate._handle("停", ts=10.249))
        self.assertTrue(gate._handle("停", ts=10.25))
        self.assertEqual(stops, ["停"])
        self.assertEqual(gate.hits, 1)

    def test_stop_gate_ignores_empty_result(self):
        gate = StopGate(lambda kw: None, clock=FakeClock(0.0))
        self.assertFalse(gate._handle("", ts=1.0))

    def test_stop_gate_filters_keywords_outside_whitelist(self):
        """模型命中非求停词（如自带的名关键词）时必须被白名单挡掉。"""
        gate = StopGate(lambda kw: None, clock=FakeClock(0.0),
                        cfg=config.VoiceConfig(kws_phrases=("停",)))
        self.assertFalse(gate._handle("周望军", ts=1.0))
        self.assertEqual(gate.filtered, 1)
        self.assertEqual(gate.hits, 0)
        self.assertTrue(gate._handle("停", ts=1.0))
        self.assertEqual(gate.hits, 1)

    def test_stop_gate_survives_missing_reset_api(self):
        """sherpa-onnx 2.x 只有 reset_stream()，旧代码调 reset() 会 AttributeError。"""
        class FakeStream:
            def __init__(self):
                self.chunks = []

            def accept_waveform(self, sr, samples):
                self.chunks.append((sr, len(samples)))

        class FakeKws:
            def __init__(self):
                self.resets = []

            def reset_stream(self, stream):
                self.resets.append(stream)

            def is_ready(self, stream):
                return False

            def decode_stream(self, stream):
                pass

            def get_result(self, stream):
                return ""

        gate = StopGate(lambda kw: None, clock=FakeClock(0.0))
        fake = FakeKws()
        gate._kws = fake
        gate._stream = FakeStream()
        gate._accept([0.0] * 160)          # 不应抛异常
        self.assertEqual(len(fake.resets), 0)


class FakeSpeaker:
    def __init__(self):
        self.said = []
        self.aborted = 0
        self.on_phrase_start = None

    def say(self, text, interruptible=True):
        self.said.append(text)
        return {"ok": True, "error": None, "phrases": _split(text),
                "truncated": False, "played_ms": 10.0}

    def abort(self):
        self.aborted += 1

    def close(self):
        pass


class FakeGate:
    def __init__(self):
        self.muted = 0
        self.started = 0

    def mute_kws(self, seconds=None):
        self.muted += 1

    def start(self):
        self.started += 1

    def close(self):
        pass


class TestVoiceCoachWiring(unittest.TestCase):
    def test_speaks_on_rep_and_records_trace(self):
        speaker, gate = FakeSpeaker(), FakeGate()
        with tempfile.TemporaryDirectory() as tmp:
            hooks = TraceHooks.from_path(os.path.join(tmp, "trace.jsonl"),
                                         ep="ep-test")
            coach = VoiceCoach(speaker=speaker, gate=gate, tracer=hooks)
            d = coach.on_rep(1, text="膝盖打开", now=1.0)
            self.assertEqual(d["action"], "speak")
            self.assertEqual(speaker.said, ["膝盖打开"])
            coach._on_phrase_start("膝盖打开")
            self.assertEqual(gate.muted, 1)
            with open(hooks.trace.path, encoding="utf-8") as f:
                kinds = [line.split('"kind": "')[1].split('"')[0]
                         for line in f]
            self.assertIn("hint_decided", kinds)
            self.assertIn("utter_start", kinds)
            self.assertIn("utter_end", kinds)

    def test_stop_aborts_freezes_and_records(self):
        speaker = FakeSpeaker()
        froze = []
        with tempfile.TemporaryDirectory() as tmp:
            hooks = TraceHooks.from_path(os.path.join(tmp, "trace.jsonl"),
                                         ep="ep-test")
            coach = VoiceCoach(speaker=speaker, tracer=hooks, on_freeze=froze.append)
            out = coach.stop("停")
            self.assertEqual(out["decision"]["action"], "stop")
            self.assertEqual(speaker.aborted, 1)
            self.assertTrue(coach.rules.frozen)
            self.assertTrue(froze)
            self.assertLessEqual(out["stop_latency_ms"], 300)
            self.assertEqual(froze, ["停"])
            with open(hooks.trace.path, encoding="utf-8") as f:
                text = f.read()
            self.assertIn('"kind": "stop_request"', text)
            self.assertIn('"kw": "停"', text)

    def test_user_speech_routes(self):
        speaker = FakeSpeaker()
        coach = VoiceCoach(speaker=speaker)
        d = coach.on_user_speech("嗯", attribution="student")
        self.assertEqual(d["action"], "presence")
        d = coach.on_user_speech("这个怎么做", attribution="student")
        self.assertEqual(d["action"], "yield")
        self.assertEqual(speaker.aborted, 1)
        self.assertFalse(coach.rules.frozen)

    def test_attach_gate_wires_mute(self):
        speaker, gate = FakeSpeaker(), FakeGate()
        coach = VoiceCoach(speaker=speaker)
        self.assertIs(coach.attach_gate(gate), gate)
        coach._on_phrase_start("慢一点")
        self.assertEqual(gate.muted, 1)

    def test_stop_during_playback_records_single_utter_end(self):
        class ReentrantSpeaker(FakeSpeaker):
            def say(self, text, interruptible=True):
                self.said.append(text)
                self.coach.stop("停")     # 模拟播放中被 KWS 打断
                return {"ok": True, "error": None, "phrases": [text],
                        "truncated": True, "played_ms": 42.0}

        speaker = ReentrantSpeaker()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trace.jsonl")
            coach = VoiceCoach(speaker=speaker,
                               tracer=TraceHooks.from_path(path, ep="ep-t"))
            speaker.coach = coach
            d = coach.on_rep(1, text="膝盖打开", now=1.0)
            self.assertEqual(d["action"], "speak")
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
            ends = [line for line in lines if '"kind": "utter_end"' in line]
            self.assertEqual(len(ends), 1)
            self.assertIn('"truncated": true', ends[0])
            self.assertIn('"stop_latency_ms"', ends[0])
            stops = [line for line in lines if '"kind": "stop_request"' in line]
            self.assertEqual(len(stops), 1)


class TestTraceHooks(unittest.TestCase):
    def test_all_voice_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trace.jsonl")
            hooks = TraceHooks.from_path(path, ep="ep-t")
            hooks.hint_decided(target_joint="knee", metric_id="knee_angle",
                               text="膝盖打开", policy="rep_boundary",
                               suppressed_by=None)
            hooks.utter_start("u-0001", "膝盖打开", phrase_count=1)
            hooks.utter_end("u-0001", True, 120.0, stop_latency_ms=250)
            hooks.user_speech("student", "stop_request", "停", 0.0,
                              near_field_ratio=0.8, latency_ms=90)
            hooks.stop_request("停", "kws")
            self.assertTrue(hooks.enabled)
            with open(path, encoding="utf-8") as f:
                lines = f.read().strip().splitlines()
            self.assertEqual(len(lines), 6)   # ep_start + 5 事件
            self.assertIn('"stop_latency_ms": 250', lines[3])
            self.assertIn('"kind": "stop_request"', lines[-1])

    def test_invalid_attribution_is_coerced(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = TraceHooks.from_path(os.path.join(tmp, "trace.jsonl"),
                                         ep="ep-t")
            hooks.user_speech("bogus", "bogus", "", 0.0)
            with open(hooks.trace.path, encoding="utf-8") as f:
                line = f.read().strip().splitlines()[-1]
            self.assertIn('"attribution": "unknown"', line)
            self.assertIn('"cls": "noise"', line)

    def test_none_tracer_is_noop(self):
        hooks = TraceHooks(None)
        self.assertFalse(hooks.enabled)
        hooks.utter_start("u", "t")
        hooks.stop_request("停")
        hooks.hint_decided()
        hooks.user_speech("student", "backchannel", "嗯", 0.0)


if __name__ == "__main__":
    unittest.main()
