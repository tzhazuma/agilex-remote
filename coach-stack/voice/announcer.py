#!/usr/bin/env python3
"""播报桥：把 trace 事件 / 跟随状态机动作翻成扬声器上的短句。

分工：
- `levels.py` 决定“该不该说、说什么”（分级 + 话术模板）；
- 本模块只做节流、去重、禁词过滤与降级，然后调 `Speaker.say()`。

为什么 speaker 可注入：真机上是 `voice.tts_say.Speaker`，离线测试是假对象；
两者只需要 `say(text) -> dict` 这一个方法。没接 speaker、模型缺失、扬声器
抛异常都只体现在返回值里，绝不向上抛——播报是附加功能，不能拖垮运动链路。

用法：
    from voice.tts_say import Speaker
    from voice.announcer import Announcer

    ann = Announcer(Speaker(), level=2)          # 0=静默 1=状态 2=教学 3=全开
    ann.speak_event({"kind": "person_detected"})
    ann.speak_event({"kind": "hint_decided", "text": "膝盖再打开一点。",
                     "at_rep_boundary": True})
    ann.speak_action(action_from_follow_state_machine, now=t)

返回值统一是 dict：
    action     "speak" | "skip"
    level      生效级别（int）
    level_name 如 "L1-status"
    text       过滤、截断后真正要播的文本
    phrases    实际送去 TTS 的小句（<= max_sentences 句）
    filtered   因禁词被剔除的小句（R10）
    skipped_by 跳过原因（见 SKIP_REASONS），speak 时为 None
    say        Speaker.say() 的原样返回（没播则为 None）
"""
import time

from .levels import (L0_SILENT, L1_STATUS, LEVEL_NAMES, AnnounceConfig,
                     LevelPolicy)
from .tts_say import _SENTENCE_SPLIT, _split, find_forbidden

# 跳过原因：调用方（harness / 测试）靠这些字符串判断，不要随手改
SKIP_REASONS = (
    "silent",              # L0 档位，或事件本身是 L0
    "level_off",           # 事件级别高于当前档位（例如 L1 档遇到教学提示）
    "unmapped",            # 没有对应规则
    "suppressed",          # 上游已压制（hint_decided.suppressed_by 等）
    "not_rep_boundary",    # R2：非 rep 边界
    "empty_text",          # 没有文本
    "forbidden_text",      # R10：整句都是禁词
    "duplicate",           # 同一事件/同一句话已播过
    "min_gap",             # R7：距上次出声不足 4 s
    "no_speaker",          # 没接扬声器（降级）
    "speaker_error",       # Speaker 抛异常（降级）
)


def _clauses(text):
    """按句读切小句；禁词必须在合并成 <=14 字之前判断，否则会连坐。"""
    return [p.strip() for p in _SENTENCE_SPLIT.split(str(text)) if p.strip()]


class Announcer:
    """事件 -> 播报的执行器；所有状态都在实例内，便于每个 episode 新建。"""

    def __init__(self, speaker=None, cfg=None, policy=None, clock=None,
                 level=None, tracer=None):
        self.cfg = cfg or AnnounceConfig()
        self.policy = policy or LevelPolicy(self.cfg.max_level)
        self.speaker = speaker
        self._clock = clock or time.monotonic
        self.tracer = tracer

        if level is not None:
            self.policy.set_level(level)
            self.cfg.max_level = int(level)

        self._last_spoke_ts = None
        self._seen = {}           # dedup key -> 首次播报时刻
        self.last_result = None
        self.utter_seq = 0

    # ------------------------------------------------------------ 配置
    @property
    def level(self):
        return self.policy.max_level

    def set_level(self, level):
        """设定播报档位（上限）：0 静默 / 1 状态 / 2 加教学 / 3 加异常。"""
        self.policy.set_level(level)
        self.cfg.max_level = int(level)
        return self.cfg.max_level

    def reset(self):
        """新 episode 开始时清空节流与去重状态，级别保持不变。"""
        self._last_spoke_ts = None
        self._seen.clear()
        self.last_result = None
        return self

    # ------------------------------------------------------------ 入口
    def speak_event(self, event, now=None):
        """trace 事件 dict 入口；不认识的 kind 安静跳过。"""
        now = self._now(now)
        if not isinstance(event, dict):
            return self._skip("unmapped", now=now)

        resolved = self.policy.resolve(event)
        if resolved is None:
            return self._skip("unmapped", now=now, kind=None)
        if resolved["skip"]:
            return self._skip(resolved["skip"], now=now,
                              level=resolved["level"], kind=resolved["kind"])

        if (resolved["requires_rep_boundary"]
                and event.get("at_rep_boundary") is False):
            return self._skip("not_rep_boundary", now=now,
                              level=resolved["level"], kind=resolved["kind"])

        return self._emit(resolved["text"], now=now,
                          level=resolved["level"], kind=resolved["kind"],
                          event=event)

    def speak_action(self, action, now=None):
        """follow_state_machine 的动作 dict 入口（读其中的 "say" 字段）。"""
        now = self._now(now)
        if not isinstance(action, dict):
            return self._skip("unmapped", now=now)
        text = str(action.get("say") or "").strip()
        if not text:
            return self._skip("empty_text", now=now, kind="follow_action")
        # 动作 dict 可以自己声明级别（例如 recover 阶段的 say 想按 L3 播）
        if action.get("level") is not None:
            return self._emit(text, now=now, level=int(action["level"]),
                              kind="follow_action", event=action)
        pseudo = dict(action, kind="follow_action", text=text)
        return self.speak_event(pseudo, now=now)

    def speak_text(self, text, now=None, level=L1_STATUS, key=None):
        """直接播一句话（不经过事件表）；仍受分级/节流/禁词约束。"""
        now = self._now(now)
        return self._emit(text, now=now, level=level, kind="text",
                          key=key)

    # ------------------------------------------------------------ 内部
    def _now(self, now):
        return self._clock() if now is None else float(now)

    def _skip(self, reason, now=None, level=None, kind=None, text="",
              filtered=None, phrases=None):
        result = {
            "action": "skip",
            "ok": False,
            "level": level,
            "level_name": LEVEL_NAMES.get(level),
            "kind": kind,
            "text": text,
            "phrases": phrases or [],
            "filtered": filtered or [],
            "skipped_by": reason,
            "say": None,
        }
        self.last_result = result
        return result

    def _dedup_keys(self, event, text, key):
        """去重键三路取“或”：同一句话、同一 key、同一 seq/id。

        为什么要文本兜底：教练提示是重复教学，但“同一句再说一遍”对学员
        只是噪音；换了一句话（哪怕同一个 reason）才是新信息。
        """
        keys = [("text", text)]
        if key is not None:
            keys.append(("key", str(key)))
        if isinstance(event, dict):
            for field_name in ("seq", "event_id", "id"):
                value = event.get(field_name)
                if value is not None:
                    keys.append(("id", str(value)))
                    break
        return keys

    def _is_duplicate(self, dedup_keys, now):
        for dedup_key in dedup_keys:
            if dedup_key not in self._seen:
                continue
            if self.cfg.dedup_window_s is None:
                return True
            if (now - self._seen[dedup_key]) < self.cfg.dedup_window_s:
                return True
        return False

    def _emit(self, text, now, level, kind, event=None, key=None):
        text = "" if text is None else str(text).strip()

        if (level is None or level <= L0_SILENT
                or self.policy.max_level <= L0_SILENT):
            return self._skip("silent", now=now, level=level, kind=kind,
                              text=text)
        if not self.policy.allows(level):
            return self._skip("level_off", now=now, level=level, kind=kind,
                              text=text)
        if not text:
            return self._skip("empty_text", now=now, level=level, kind=kind)

        # R10：先按小句剔除禁词，再把剩下的小句拼回文本
        kept, filtered = [], []
        for clause in _clauses(text):
            hits = find_forbidden(clause, self.cfg.forbidden_words)
            if hits:
                filtered.append(clause)
            else:
                kept.append(clause)
        if not kept:
            return self._skip("forbidden_text", now=now, level=level,
                              kind=kind, text=text, filtered=filtered)
        clean = "".join(kept)

        dedup_keys = self._dedup_keys(event, clean, key)
        if self._is_duplicate(dedup_keys, now):
            return self._skip("duplicate", now=now, level=level, kind=kind,
                              text=clean, filtered=filtered)
        if (self._last_spoke_ts is not None
                and (now - self._last_spoke_ts) < self.cfg.min_gap_s):
            return self._skip("min_gap", now=now, level=level, kind=kind,
                              text=clean, filtered=filtered)

        phrases = _split(clean, self.cfg.max_chars)
        if not phrases:
            return self._skip("empty_text", now=now, level=level, kind=kind,
                              text=clean, filtered=filtered)
        truncated = len(phrases) > self.cfg.max_sentences
        phrases = phrases[:self.cfg.max_sentences]

        if self.speaker is None or not callable(getattr(self.speaker, "say", None)):
            return self._skip("no_speaker", now=now, level=level, kind=kind,
                              text="".join(phrases), filtered=filtered,
                              phrases=phrases)

        say = self._say("".join(phrases))
        if isinstance(say, dict):
            ok = bool(say.get("ok", False))
        else:
            ok = say is not None
            say = {"ok": ok, "raw": say}

        if not ok:
            reason = "speaker_error"
            if isinstance(say, dict) and say.get("error"):
                reason = str(say["error"])
            return {
                "action": "skip", "ok": False, "level": level,
                "level_name": LEVEL_NAMES.get(level), "kind": kind,
                "text": "".join(phrases), "phrases": phrases,
                "filtered": filtered, "skipped_by": reason, "say": say,
            }

        self.utter_seq += 1
        self._last_spoke_ts = now
        for dedup_key in dedup_keys:
            self._seen[dedup_key] = now
        result = {
            "action": "speak",
            "ok": True,
            "level": level,
            "level_name": LEVEL_NAMES.get(level),
            "kind": kind,
            "utter_id": "a-%04d" % self.utter_seq,
            "text": "".join(phrases),
            "phrases": phrases,
            "filtered": filtered,
            "truncated": truncated,
            "skipped_by": None,
            "say": say,
        }
        self.last_result = result
        return result

    def _say(self, text):
        """降级点：扬声器缺失/模型缺失/设备异常都在这里收住。"""
        try:
            return self.speaker.say(text)
        except Exception as exc:   # 播报是附加功能，绝不上抛
            return {"ok": False, "error": "speaker_error", "detail": str(exc),
                    "text": text}
