#!/usr/bin/env python3
"""健身教练语音编排：R1-R10 规则引擎 + 三件套接线（research-E §3.4）。

分层：
- CoachRules 是纯逻辑（无音频、无模型），所有决定都返回 dict，便于离线测试；
- VoiceCoach 组合 Speaker / StopGate / ASRStream / TraceHooks，把规则决定落到
  “静音 + 冻结 + 出声”这些副作用上。

规则覆盖：
  R1  端点/语义完整（utterance_complete）
  R2  只在 rep 边界出声（decide_hint 的 at_rep_boundary）
  R3  求停优先级最高（decide_stop -> abort + freeze）
  R4  短附和只更新在场状态（action="presence"）
  R5  旁人默认不响应，除非寻址词 + 近场占优（action="ignore"/"respond"）
  R6  一次 <=2 句、每句 <=14 字（hint 决策里切分并截断）
  R7  两次提示 >=1 rep 且 >=4 s（same_rep / min_gap）
  R8  出声前报名（announce=True 时加“我说一句”前缀）
  R9  归属不明不响应（unattributed_speech）
  R10 播报文本禁词（不可播，suppressed_by="forbidden_text"）
"""
import time

from . import config
from .trace_hooks import TraceHooks
from .tts_say import _split, find_forbidden

# R1：句子以这些词收尾时视为“没说完”
_INCOMPLETE_TAILS = ("然后", "就是", "因为", "所以", "而且", "但是", "还是",
                     "或者", "跟", "和", "的", "了", "、")

_ALLOWED_ATTRIBUTION = ("student", "bystander", "unknown")


def _normalize_text(text):
    """去掉空白与句读，用于短附和/口令的精确比对。"""
    return "".join(ch for ch in (text or "") if ch.strip()
                   and ch not in "，。！？、；,.!?;：:")


class CoachRules:
    """R1-R10 纯规则引擎；不做 IO，不加载模型。"""

    def __init__(self, cfg=None, clock=None):
        self.cfg = cfg or config.VoiceConfig()
        self._clock = clock or time.monotonic

        self.frozen = False
        self.last_hint_ts = None
        self.last_hint_rep = None
        self.hint_total = 0
        self.presence = {"present": False, "attentive": False,
                         "last_ack_ts": None}
        self.last_decision = None

    # ---------------------------------------------------------- R1 语义端点
    def utterance_complete(self, silence_s, text):
        """R1：静音 >1.2 s 且不像连接词收尾，才算“说完了”。"""
        if silence_s is None or silence_s < config.UTTERANCE_END_SILENCE:
            return False
        normalized = _normalize_text(text)
        if not normalized:
            return False
        return not normalized.endswith(_INCOMPLETE_TAILS)

    # ---------------------------------------------------------- 求停 R3
    def _stop_decision(self, kw, text="", cls="stop_request"):
        self.frozen = True
        return {
            "action": "stop",
            "priority": "max",
            "abort": True,
            "freeze": True,
            "kw": kw,
            "text": text,
            "cls": cls,
            "reason": "stop_request",
            "suppressed_by": None,
        }

    def decide_stop(self, kw="停", text=""):
        """R3：明确求停最高优先级（调用方负责 abort + freeze）。"""
        return self._stop_decision(kw, text=text or kw)

    # ---------------------------------------------------------- 出声 R2/R6/R7/R8
    def decide_hint(self, at_rep_boundary, text=None, rep_index=None,
                    now=None, metric_id=None, target_joint=None,
                    policy="rep_boundary", announce=False):
        """决定这次 rep 边界要不要出声；返回 {"action": "speak"|"suppress", ...}。"""
        now = self._clock() if now is None else now
        base = {
            "text": text,
            "phrases": [],
            "target_joint": target_joint,
            "metric_id": metric_id,
            "policy": policy,
            "rep_index": rep_index,
            "suppressed_by": None,
            "reason": None,
        }

        def suppress(reason):
            decision = dict(base, action="suppress", reason=reason,
                            suppressed_by=reason)
            self.last_decision = decision
            return decision

        # 求停之后冻结期不再主动提示
        if self.frozen:
            return suppress("frozen")
        # R2：只在 rep 边界出声
        if not at_rep_boundary:
            return suppress("not_rep_boundary")
        if text is None or not str(text).strip():
            return suppress("no_text")

        full_text = str(text).strip()
        if announce:
            full_text = "%s，%s" % (self.cfg.announce_prefix, full_text)
        # R10：禁词绝不进入播报
        if find_forbidden(full_text, self.cfg.forbidden_words):
            return suppress("forbidden_text")

        # R7：至少隔 1 个 rep 且至少 4 s
        if rep_index is not None and rep_index == self.last_hint_rep:
            return suppress("same_rep")
        if self.last_hint_ts is not None:
            gap = now - self.last_hint_ts
            if gap < self.cfg.min_gap_between_hints:
                return suppress("min_gap")

        # R6：短句切分，一次最多 N 句
        phrases = _split(full_text, self.cfg.max_chars_per_sentence)
        if not phrases:
            return suppress("no_text")
        kept = phrases[:self.cfg.max_sentences_per_hint]
        trimmed = len(phrases) > len(kept)

        decision = dict(
            base,
            action="speak",
            text="".join(kept),
            phrases=kept,
            trimmed=trimmed,
            announce=bool(announce),
        )
        self.last_hint_ts = now
        self.last_hint_rep = rep_index
        self.hint_total += 1
        self.last_decision = decision
        return decision

    # ---------------------------------------------------------- 用户语音 R3/R4/R5/R9
    def decide_user_speech(self, text="", attribution="student", cls=None,
                           near_field_ratio=None, now=None, asr_conf=None):
        """对一句（或一次）用户语音做归因与动作判定。"""
        now = self._clock() if now is None else now
        text = text or ""
        normalized = _normalize_text(text)
        attribution = (attribution if attribution in _ALLOWED_ATTRIBUTION
                       else "unknown")

        # R3：文本里出现求停词 -> 最高优先级，先于一切分类
        hit = next((w for w in self.cfg.stop_words if w in text), None)
        if cls == "stop_request" or hit:
            decision = self._stop_decision(hit or "stop_request", text=text)
            decision["attribution"] = attribution
            decision["asr_conf"] = asr_conf
            self.last_decision = decision
            return decision

        # R9：归属不明（VAD 说有语音但不知道是谁）-> 不响应
        if attribution == "unknown" or cls == "noise":
            decision = {
                "action": "ignore",
                "cls": "noise",
                "attribution": "unknown",
                "text": text,
                "reason": "unattributed_speech",
                "suppressed_by": "unattributed_speech",
            }
            self.last_decision = decision
            return decision

        # R5：旁人语音默认不响应；寻址词 + 近场占优才理会
        if attribution == "bystander":
            addressed = any(w in text for w in self.cfg.address_words) or (
                bool(self.cfg.student_name) and self.cfg.student_name in text)
            if not addressed:
                decision = {
                    "action": "ignore", "cls": "side_talk",
                    "attribution": "bystander", "text": text,
                    "reason": "bystander_not_addressed",
                    "suppressed_by": "bystander_not_addressed",
                }
            elif near_field_ratio is None:
                decision = {
                    "action": "ignore", "cls": "side_talk",
                    "attribution": "bystander", "text": text,
                    "reason": "near_field_unknown",
                    "suppressed_by": "near_field_unknown",
                }
            elif near_field_ratio < self.cfg.near_field_ratio:
                decision = {
                    "action": "ignore", "cls": "side_talk",
                    "attribution": "bystander", "text": text,
                    "reason": "far_field",
                    "suppressed_by": "far_field",
                }
            else:
                decision = {
                    "action": "respond", "cls": "side_talk",
                    "attribution": "bystander", "text": text,
                    "reason": "addressed_near_field",
                    "suppressed_by": None,
                }
            self.last_decision = decision
            return decision

        # R4：学员的短附和只更新在场状态，不算求停、不算“懂了”
        if cls == "backchannel" or (
                normalized and normalized.lower() in self.cfg.backchannel_words):
            self.presence["present"] = True
            self.presence["attentive"] = True
            self.presence["last_ack_ts"] = now
            decision = {
                "action": "presence",
                "cls": "backchannel",
                "attribution": attribution,
                "text": text,
                "updates": dict(self.presence),
                "reason": "backchannel",
                "suppressed_by": None,
            }
            self.last_decision = decision
            return decision

        # 学员本人说话（非求停、非附和）：让出话轮，停止当前播报去听
        decision = {
            "action": "yield",
            "cls": "barge_in",
            "attribution": "student",
            "text": text,
            "abort_audio": True,
            "freeze": False,
            "reason": "student_speaking",
            "suppressed_by": None,
        }
        self.last_decision = decision
        return decision



class VoiceCoach:
    """把规则决定落到音频与 trace 上的编排器。"""

    def __init__(self, speaker=None, gate=None, asr=None, tracer=None,
                 cfg=None, rules=None, on_freeze=None, clock=None):
        self.cfg = cfg or config.VoiceConfig()
        self._clock = clock or time.monotonic
        self.speaker = speaker
        self.gate = gate
        self.asr = asr
        self.tracer = tracer if tracer is not None else TraceHooks(None)
        self.rules = rules or CoachRules(self.cfg, clock=self._clock)
        self.on_freeze = on_freeze

        self._utter_id = None
        self._utter_seq = 0
        self._utter_started_ts = None
        self._last_stop_latency_ms = None

        # TTS 每小句起播时拉一次 KWS 回声保护窗
        if gate is not None:
            self.attach_gate(gate)

    def attach_gate(self, gate):
        """后挂 StopGate（先建 VoiceCoach、再用 coach.stop 建 gate 时使用）。"""
        self.gate = gate
        if self.speaker is not None:
            self.speaker.on_phrase_start = self._on_phrase_start
        return gate

    # ------------------------------------------------------------ 接线
    def _on_phrase_start(self, phrase):
        if self.gate is not None:
            self.gate.mute_kws()

    def start(self):
        if self.gate is not None:
            self.gate.start()
        if self.asr is not None:
            self.asr.start()
        return self

    def close(self):
        if self.asr is not None:
            self.asr.close()
        if self.gate is not None:
            self.gate.close()
        if self.speaker is not None:
            self.speaker.close()

    # ------------------------------------------------------------ R3 求停
    def stop(self, kw="停", src="kws"):
        """求停旁路：abort 播放 + 冻结机械臂 + trace；返回含实测延迟的决定。"""
        t_hit = self._clock()
        decision = self.rules.decide_stop(kw)
        if self.speaker is not None:
            self.speaker.abort()
        t_abort = self._clock()
        latency_ms = max(0.0, (t_abort - t_hit) * 1000.0)
        self._last_stop_latency_ms = latency_ms

        if self.on_freeze is not None:
            self.on_freeze(kw)
        self.tracer.stop_request(kw, src)
        if self._utter_id is not None:
            played_ms = (max(0.0, (t_abort - self._utter_started_ts) * 1000.0)
                         if self._utter_started_ts is not None else 0.0)
            self.tracer.utter_end(self._utter_id, truncated=True,
                                  played_ms=played_ms,
                                  stop_latency_ms=latency_ms)
            self._utter_id = None
            self._utter_started_ts = None
        return {"decision": decision, "stop_latency_ms": latency_ms}

    handle_stop = stop

    # ------------------------------------------------------------ R2 提示
    def on_rep(self, rep_index, at_rep_boundary=True, text=None,
               metric_id=None, target_joint=None, now=None, announce=False):
        """rep 边界入口：规则决定 + （可选）真正播报。"""
        decision = self.rules.decide_hint(
            at_rep_boundary=at_rep_boundary, text=text, rep_index=rep_index,
            now=now, metric_id=metric_id, target_joint=target_joint,
            announce=announce)
        self.tracer.hint_decided(
            target_joint=decision.get("target_joint"),
            metric_id=decision.get("metric_id"),
            text=decision.get("text"),
            policy=decision.get("policy"),
            suppressed_by=decision.get("suppressed_by"))
        if decision["action"] == "speak":
            decision["say"] = self._speak(decision)
        return decision

    def _speak(self, decision):
        """执行播报并记录 utter_start / utter_end。"""
        self._utter_seq += 1
        utter_id = "u-%04d" % self._utter_seq
        self._utter_id = utter_id
        self._utter_started_ts = self._clock()
        self.tracer.utter_start(utter_id, decision["text"],
                                phrase_count=len(decision["phrases"]))
        if self.speaker is None:
            self._utter_id = None
            self._utter_started_ts = None
            return {"ok": False, "error": "no_speaker", "truncated": False,
                    "played_ms": 0.0}
        result = self.speaker.say(decision["text"])
        # stop() 可能已经在播放期间写掉 utter_end；避免重复记录
        if self._utter_id == utter_id:
            stop_latency = (self._last_stop_latency_ms
                            if result.get("truncated") else None)
            self.tracer.utter_end(utter_id,
                                  truncated=bool(result.get("truncated")),
                                  played_ms=float(result.get("played_ms") or 0.0),
                                  stop_latency_ms=stop_latency)
            self._utter_id = None
            self._utter_started_ts = None
        return result

    # ------------------------------------------------------------ R4/R5/R9 用户语音
    def on_user_speech(self, text="", attribution="student", cls=None,
                       near_field_ratio=None, asr_conf=0.0, latency_ms=None):
        decision = self.rules.decide_user_speech(
            text=text, attribution=attribution, cls=cls,
            near_field_ratio=near_field_ratio, now=self._clock(),
            asr_conf=asr_conf)
        self.tracer.user_speech(
            attribution=decision.get("attribution", "unknown"),
            cls=decision.get("cls", "noise"),
            text=text,
            asr_conf=asr_conf,
            near_field_ratio=near_field_ratio,
            latency_ms=latency_ms)

        if decision["action"] == "stop":
            # ASR 兜底求停也走减法旁路；trace schema 只有 kws/button/remote，
            # 这里按 kws 记为同一条安全路径（真正的低延迟路径仍是 StopGate）。
            self.stop(decision.get("kw", "停"), src="kws")
        elif decision["action"] == "yield":
            if self.speaker is not None:
                self.speaker.abort()
        return decision
