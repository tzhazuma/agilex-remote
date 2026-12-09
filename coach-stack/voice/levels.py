#!/usr/bin/env python3
"""播报分级（L0-L3）与 trace 事件 -> 文本的映射表。

为什么单独一层：分级是产品决策（同一事件在不同场景该不该出声），话术模板
会随训练内容频繁调整；两者都和“节流 / 去重 / 调扬声器”分开，改话术不必
碰播放逻辑，也便于离线单测。

分级（档位是**上限**，逐级向上打开）：
  L0  静默（默认）——出厂默认不播，避免第一次上机就打扰学员
  L1  状态短语     ——找到人 / 在看哪 / 视野变化 / 到位
  L2  教学提示     ——posture_eval、tpose_eval 的短句，只在 rep 边界
  L3  异常         ——掉线、跟丢、安全门拒绝（要播异常就把档位开到 3）

`Announcer(level=2)` = 播 L1+L2；单条事件的级别在 `DEFAULT_RULES` 里，
改这里就能重新分级；`LevelPolicy.set_rule()` 可在运行时覆盖单条话术。
"""
from dataclasses import dataclass, field

from . import config

L0_SILENT = 0
L1_STATUS = 1
L2_HINT = 2
L3_ALERT = 3

LEVEL_NAMES = {
    L0_SILENT: "L0-silent",
    L1_STATUS: "L1-status",
    L2_HINT: "L2-hint",
    L3_ALERT: "L3-alert",
}

# 关节名 -> 中文部位。播报只说“左臂”这种粒度，不念 left_elbow。
JOINT_LABELS = {
    "left_shoulder": "左肩", "right_shoulder": "右肩",
    "left_elbow": "左臂", "right_elbow": "右臂",
    "left_wrist": "左手腕", "right_wrist": "右手腕",
    "left_hip": "左髋", "right_hip": "右髋",
    "left_knee": "左膝", "right_knee": "右膝",
    "left_ankle": "左脚踝", "right_ankle": "右脚踝",
    "spine": "背部", "torso": "躯干", "nose": "头部",
}


@dataclass(frozen=True)
class EventRule:
    """一条事件的播报规则（级别 + 话术 + 前置条件）。

    variant_field/variants 处理“同一种事件、不同原因说不同话”，例如
    view_lost 的 reason=blur 和 reason=out_of_frame。
    """

    level: int
    template: str = ""
    variant_field: str = None
    variants: dict = field(default_factory=dict)
    requires_rep_boundary: bool = False   # R2：教学提示只在 rep 边界
    requires_text: bool = False           # 文本由事件携带（hint / 状态机 say）
    suppressed_when: str = None           # 该字段为真时不播（如 suppressed_by）


DEFAULT_RULES = {
    # --- 找人 / 视野：事件发生即播，靠最小间隔兜底 -------------------------
    "person_detected": EventRule(L1_STATUS, "找到你了"),
    "person_lost": EventRule(L3_ALERT, "我跟不上你了，先看看周围"),
    "view_lost": EventRule(
        L1_STATUS, "我看不清了，我换个位置",
        variant_field="reason",
        variants={
            "blur": (L1_STATUS, "画面有点糊，我换个位置"),
            "out_of_frame": (L1_STATUS, "你出画了，我换个位置"),
        }),
    "view_restored": EventRule(L1_STATUS, "又能看清了"),
    "arrived": EventRule(L1_STATUS, "到位了"),
    "joint_focus": EventRule(L1_STATUS, "在看你{joint}"),
    "correction": EventRule(L1_STATUS, "刚才那句是{text}"),

    # --- 教学提示：L2，只在 rep 边界出声（R2）------------------------------
    "hint_decided": EventRule(
        L2_HINT, "{text}", requires_rep_boundary=True,
        requires_text=True, suppressed_when="suppressed_by"),

    # --- 异常：L3 ----------------------------------------------------------
    "refuse": EventRule(L3_ALERT, "安全门没放行，这个动作不做"),
    "link_lost": EventRule(L3_ALERT, "我这边掉线了"),
    "link_restored": EventRule(L1_STATUS, "连接回来了"),
    "recover_enter": EventRule(
        L1_STATUS, "我换个位置再看看",
        variant_field="trigger",
        variants={
            "person_lost": (L3_ALERT, "我跟不上你了"),
            "gate_refused": (L3_ALERT, "安全门没放行，我先守在这里"),
            "view_lost_persist": (L1_STATUS, "还是看不清，我换个位置"),
        }),

    # --- 求停只做减法：这条事件永远不出声（R3 / R10）-----------------------
    "stop_request": EventRule(L0_SILENT, ""),

    # --- 跟随状态机的动作（act["say"] 已经是成品短句）----------------------
    "follow_action": EventRule(L1_STATUS, "{text}", requires_text=True),
}


class AnnounceConfig:
    """播报桥的门槛值；默认值尽量复用 config，避免两套数字漂移。"""

    def __init__(self, max_level=L0_SILENT, min_gap_s=None,
                 max_sentences=None, max_chars=None, dedup_window_s=30.0,
                 forbidden_words=None):
        base = config.VoiceConfig()
        self.max_level = int(max_level)
        self.min_gap_s = (base.min_gap_between_hints if min_gap_s is None
                          else float(min_gap_s))
        self.max_sentences = (base.max_sentences_per_hint
                              if max_sentences is None else int(max_sentences))
        self.max_chars = (base.max_chars_per_sentence
                          if max_chars is None else int(max_chars))
        # None = 同一句话整场只播一次；给秒数则在该窗口内去重
        self.dedup_window_s = dedup_window_s
        self.forbidden_words = (base.forbidden_words if forbidden_words is None
                                else tuple(forbidden_words))


class LevelPolicy:
    """档位（max_level）+ 事件 -> 文本的解析；不做节流、不碰音频。"""

    def __init__(self, max_level=L0_SILENT, rules=None, joint_labels=None):
        self.max_level = int(max_level)
        self.rules = dict(DEFAULT_RULES if rules is None else rules)
        self.joint_labels = dict(JOINT_LABELS if joint_labels is None
                                 else joint_labels)

    def set_level(self, level):
        """设定播报档位；0 = 全静默，3 = 连异常一起播。"""
        self.max_level = int(level)
        return self.max_level

    def allows(self, level):
        """该级别在当前档位下是否出声（L0 档位下任何事件都不播）。"""
        if self.max_level <= L0_SILENT:
            return False
        return level is not None and L0_SILENT < level <= self.max_level

    def set_rule(self, kind, rule):
        self.rules[kind] = rule
        return rule

    def joint_label(self, joint):
        if not joint:
            return ""
        return self.joint_labels.get(joint, str(joint))

    def level_of(self, event):
        """事件声明的级别；未注册的事件返回 None（不代表是否允许播）。"""
        resolved = self.resolve(event)
        return None if resolved is None else resolved["level"]

    def resolve(self, event):
        """事件 -> {level, text, requires_rep_boundary, skip, kind}。

        返回 None 表示“没有这条规则，没什么可说的”；skip 字段非空表示
        规则命中了但按条件不该出声（如 hint 已被上游压制）。
        """
        if not isinstance(event, dict):
            return None
        kind = event.get("kind")
        rule = self.rules.get(kind)
        if rule is None:
            return None

        level, template = rule.level, rule.template
        if rule.variant_field:
            variant = event.get(rule.variant_field)
            if variant in rule.variants:
                level, template = rule.variants[variant]

        out = {"kind": kind, "level": level, "text": "",
               "requires_rep_boundary": bool(rule.requires_rep_boundary),
               "skip": None}

        if rule.suppressed_when and event.get(rule.suppressed_when):
            out["skip"] = "suppressed"
            return out

        text = self._render(template, event) if template else ""
        if rule.requires_text and not text.strip():
            out["skip"] = "empty_text"
            return out
        out["text"] = text
        return out

    def _render(self, template, event):
        values = {k: ("" if v is None else str(v)) for k, v in event.items()}
        joint = event.get("joint") or event.get("target_joint")
        values["joint"] = self.joint_label(joint) if joint else ""
        try:
            return template.format(**values).strip()
        except (KeyError, IndexError, ValueError):
            # 话术模板写错不该把播报链路拖死，原样返回便于发现问题
            return template.strip()
