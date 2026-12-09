#!/usr/bin/env python3
"""耳朵：中文口令解析器（P5）。

把 ASR（sherpa-onnx streaming zipformer-zh）输出的中文文本解析成结构化意图，
再映射到 `kimi-harness/catalog.json` 里的技能名与参数，最后过一道安全审查。
纯规则、纯逻辑：不加载模型、不访问网络、不依赖音频设备，可直接离线测试。

输出结构（`parse()`）：

    {
      "intent": str,          # 见 INTENTS
      "slot": {...},          # 解析出的实体（方向/距离/侧别/身体部位/动作名）
      "confidence": float,    # 0.0–1.0，规则命中越精确越高
      "skill": str | None,    # catalog 技能名；None 表示只回复不动手
      "args": {...},          # 技能参数（`drive_distance` 的距离已夹到技能上限）
      "say": str,             # 回复语，保证不含 TTS 禁词
      "requires_motion": bool,
      "safety": {...} | None, # 运动类意图必带：max_step_m / operator / 票据 / 气泡
    }

安全审查（`review()`）在解析结果上再加 `ok` / `reason`：

- 距离 > 0.5 m -> `distance_too_large`
- 需要接触人手（抓/拉/扶/握/牵/抱/碰/摸）-> `contact_with_human`
- 未知运动词（跑/跳/转圈/掉头/加速/冲/爬/飞/翻/蹲下/躺下/打滚/跳舞）
  -> `unknown_motion_word`
- 标了 `requires_motion` 却没有技能或没有安全约束 -> `missing_skill` /
  `missing_safety`

拒绝时技能与参数被清空（原值保留在 `requested_skill`），`requires_motion`
置 False，`say` 换成礼貌拒绝话术。所有 `say` 都不含 `停/别动/等一下`，
避免被本地 KWS 当成求停词（R10）。

用法：

    from voice.commands import parse_command, CommandParser

    out = parse_command("退后一点")
    if out["ok"]:
        bridge.propose(out["skill"], out["args"])

    parser = CommandParser()
    parser.parse("机械臂举起来")
    parser.review(parser.parse("退后一米"))

技能映射（与 catalog 对齐）：

| 意图 | intent | skill | args |
|---|---|---|---|
| 退后 | drive_backward | drive_distance | distance_m=-0.2, speed_mps=0.08 |
| 向前 | drive_forward | drive_distance | distance_m=+0.2, speed_mps=0.08 |
| 靠近 | drive_approach | drive_distance | distance_m=+0.15 |
| 求停 | stop | drive_stop | {}（减法旁路，不取票据） |
| 抬臂 | arm_raise | move_joint | arm=0(左)/1(右), joint=1, delta_deg=+8 |
| 放臂 | arm_lower | move_joint | arm=0(左)/1(右), joint=1, delta_deg=-8 |
| 指向 | point_target | point_target | arm=left/right, target_body_part=... |
| 看关节 | look_at_joint | person_pose | cam=0（关节在 slot.joint） |
| 报动作 | pose_claim | posture_eval | cam=0, person_index=0 |
| 求评价 | ask_feedback | posture_eval | cam=0, person_index=0 |
| 问原因 | ask_why | None | {} |
"""
import re
import unicodedata

from . import config

# 全部意图名；测试与下游 dispatch 都以此为准
INTENTS = (
    "drive_backward",
    "drive_forward",
    "drive_approach",
    "stop",
    "arm_raise",
    "arm_lower",
    "point_target",
    "look_at_joint",
    "pose_claim",
    "ask_feedback",
    "ask_why",
    "contact_request",
    "unknown",
)

# 求停词（R3）：只要出现就恒为 stop，且先于一切分类。
# 注意不含“不对”——“对不对/对吗”在中文里是疑问句，不能当求停。
STOP_WORDS = ("等一下", "别动", "不要动", "站住", "刹车", "停")

# 接触类动词：命中即视为“要碰人手/身体”，安全审查整条拒绝
CONTACT_VERBS = ("抓住", "抓", "拉住", "拉", "扶着", "扶", "握住", "握",
                 "牵着", "牵", "抱住", "抱", "碰", "摸")
CONTACT_OBJECTS = ("我", "手", "胳膊", "手臂", "身体", "腰", "肩", "腿")

# 不认识的机器人运动词：不是“不会做”，而是“这个动作不在安全白名单里”
UNKNOWN_MOTION_WORDS = ("跑", "跳", "转圈", "掉头", "加速", "冲", "爬",
                        "飞", "翻跟头", "翻", "蹲下", "躺下", "打滚", "跳舞")

# 动作自报（观察类）：ASR 可能输出 “T-Pose”“T pose”“tpose”
POSE_WORDS = (
    ("tpose", "t_pose"), ("t字", "t_pose"), ("t形", "t_pose"),
    ("深蹲", "squat"), ("平板支撑", "plank"), ("弓步", "lunge"),
    ("开合跳", "jumping_jack"), ("俯卧撑", "pushup"),
    ("举手", "arms_up"), ("站立", "stand"), ("站直", "stand"),
)

# 身体部位：长别名优先，避免“手腕”被“手”抢先匹配
BODY_PARTS = (
    ("膝关节", "knee"), ("膝盖", "knee"), ("肩膀", "shoulder"),
    ("肩", "shoulder"), ("手肘", "elbow"), ("肘部", "elbow"),
    ("肘", "elbow"), ("手腕", "wrist"), ("腕", "wrist"), ("膝", "knee"),
    ("脚踝", "ankle"), ("踝", "ankle"), ("髋", "hip"), ("胯", "hip"),
    ("腰", "waist"), ("脖子", "neck"), ("头", "head"), ("胸", "chest"),
    ("背", "back"), ("手", "hand"), ("脚", "foot"), ("腿", "leg"),
    ("臂", "arm"),
)

_PART_CN = {
    "knee": "膝盖", "shoulder": "肩", "elbow": "肘", "wrist": "手腕",
    "ankle": "脚踝", "hip": "髋", "waist": "腰", "neck": "脖子",
    "head": "头", "chest": "胸", "back": "背", "hand": "手",
    "foot": "脚", "leg": "腿", "arm": "臂",
}

_SIDE_CN = {"left": "左", "right": "右", "both": "两"}

# 关节编号：catalog 的 move_joint.joint 是 0–5；1 在本项目约定为肩俯仰
_SHOULDER_JOINT = 1
# the harness passes this index straight to the remote API, where the
# convention is arm=0 -> left, arm=1 -> right (see 框架v2 禁令 1l)
_ARM_INDEX = {"left": 0, "right": 1, "both": 0}

_POSE_SAY = {
    "t_pose": "收到，我按 T-Pose 检查肩肘。",
    "squat": "收到，我按深蹲看膝盖和髋。",
    "plank": "收到，我按平板支撑看躯干。",
    "lunge": "收到，我按弓步看前后腿。",
    "jumping_jack": "收到，我按开合跳看左右对称。",
    "pushup": "收到，我按俯卧撑看肩肘。",
    "arms_up": "收到，我按举手看两臂高度。",
    "stand": "收到，我按站姿看左右对称。",
}

# 拒绝话术：礼貌、可执行，且逐条不含 TTS 禁词（停/别动/等一下）
REJECT_SAY = {
    "distance_too_large": "这个距离超过我的单次上限，一次最多走半米，可以分两步说。",
    "contact_with_human": "我不直接碰你的身体，请用手势或口令示意位置。",
    "unknown_motion_word": "这个动作我还不熟，换个说法，或者让我先看一遍。",
    "missing_skill": "这条指令我还没接上能力，先记下来。",
    "missing_safety": "这条指令缺少安全约束，我先不执行。",
    "forbidden_say": "这句话我不能照念，换个说法吧。",
}

_RE_NUM_UNIT = re.compile(r"(\d+(?:\.\d+)?)\s*(厘米|cm|公分|米|m)")
_RE_CN_UNIT = re.compile(r"([零一二两三四五六七八九十]+)\s*(厘米|cm|公分|米|m)")

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

_RE_PUNCT = re.compile(r"[\s，。！？、；：,.!?;:（）()【】\[\]“”\"'‘’\-_/]+")


def _normalize(text):
    """NFKC 归一 + 小写：全角数字、全角字母、大写 T 都能统一匹配。"""
    return unicodedata.normalize("NFKC", "" if text is None else str(text)).lower()


def _compact(text):
    """去掉空白与标点，用于短语匹配。"""
    return _RE_PUNCT.sub("", _normalize(text))


def _cn_to_number(chars):
    """中文数字（零–九十九）转 int；无法解析返回 None。"""
    if not chars:
        return None
    if "十" in chars:
        left, _, right = chars.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if left and left not in _CN_DIGITS:
            return None
        if right and right not in _CN_DIGITS:
            return None
        return tens * 10 + ones
    if len(chars) != 1:
        return None
    return _CN_DIGITS.get(chars)


def _to_meters(value, unit):
    """厘米/cm/公分 -> 米；米/m 原样。"""
    return value * 0.01 if unit in ("厘米", "cm", "公分") else value


def _extract_distance(text):
    """从文本里抽绝对距离（米）；没有显式距离时返回 None。

    显式 > 中文数字 > 半米/半步 > 模糊量词。
    """
    norm = _normalize(text)
    match = _RE_NUM_UNIT.search(norm)
    if match:
        return _to_meters(float(match.group(1)), match.group(2))
    match = _RE_CN_UNIT.search(norm)
    if match:
        number = _cn_to_number(match.group(1))
        if number is not None:
            return _to_meters(float(number), match.group(2))
    compact = _compact(text)
    if "半米" in compact:
        return 0.5
    if "半步" in compact:
        return 0.25
    if "一点点" in compact or "稍微" in compact or "稍稍" in compact:
        return config.COMMAND_FUZZY_STEP_M
    if "一点" in compact:
        return config.COMMAND_DEFAULT_STEP_M
    return None


def _clamp_step(meters):
    """夹到 catalog 的 drive_distance 上限（±0.25 m）。"""
    limit = config.COMMAND_SKILL_STEP_M
    return round(max(-limit, min(limit, meters)), 3)


def _side(text):
    """返回 left / right / both / None。"""
    compact = _compact(text)
    has_left, has_right = "左" in compact, "右" in compact
    if has_left and has_right:
        return "both"
    if has_left:
        return "left"
    if has_right:
        return "right"
    return None


def _body_part(text):
    """返回 (部位 canonical, 中文别名) 或 (None, None)。"""
    compact = _compact(text)
    for alias, part in BODY_PARTS:
        if alias in compact:
            return part, alias
    return None, None


def _is_contact(text):
    compact = _compact(text)
    return (any(v in compact for v in CONTACT_VERBS)
            and any(o in compact for o in CONTACT_OBJECTS))


def _joint_label(side, part):
    """left + elbow -> left_elbow；无侧别时只给 elbow。"""
    return "%s_%s" % (side, part) if side else part


def _safety_drive():
    """底盘运动的安全约束：限速、单步上限、operator 在场、票据、气泡。"""
    return {
        "max_step_m": config.COMMAND_MAX_STEP_M,
        "skill_step_limit_m": config.COMMAND_SKILL_STEP_M,
        "speed_mps": config.COMMAND_SPEED_MPS,
        "bubble_m": config.COMMAND_BUBBLE_M,
        "requires_operator": True,
        "requires_ticket": True,
        "requires_lease": True,
        "preempt": False,
    }


def _safety_arm(skill):
    """机械臂运动的安全约束；point_target 本身是只读规划器。"""
    safety = {
        "max_step_m": 0.0,
        "max_joint_delta_deg": 10.0,
        "bubble_m": config.COMMAND_BUBBLE_M,
        "requires_operator": True,
        "requires_ticket": True,
        "requires_lease": True,
        "preempt": False,
    }
    if skill == "point_target":
        safety["plan_only"] = True
        safety["min_clearance_m"] = 0.1
    return safety


def _safety_stop():
    """求停是减法旁路：不取票据、不需要 operator 确认，但要保持租约语义。"""
    return {
        "max_step_m": 0.0,
        "bubble_m": config.COMMAND_BUBBLE_M,
        "requires_operator": False,
        "requires_ticket": False,
        "requires_lease": True,
        "preempt": True,
    }


def _result(intent, slot, confidence, skill=None, args=None, say="",
            requires_motion=False, safety=None):
    """统一的意图字典；保证键集合稳定。"""
    return {
        "intent": intent,
        "slot": dict(slot or {}),
        "confidence": round(float(confidence), 2),
        "skill": skill,
        "args": dict(args or {}),
        "say": say,
        "requires_motion": bool(requires_motion),
        "safety": safety,
    }


def _cm_text(meters):
    """0.2 -> 20；1.35 -> 135，用于回复语。"""
    return int(round(abs(meters) * 100))


def _drive(direction, text):
    """构造三条底盘意图之一。direction: backward / forward / approach。"""
    magnitude = _extract_distance(text)
    if magnitude is None:
        magnitude = (config.COMMAND_APPROACH_STEP_M
                     if direction == "approach"
                     else config.COMMAND_DEFAULT_STEP_M)
    sign = -1.0 if direction == "backward" else 1.0
    requested = round(sign * magnitude, 3)
    distance = _clamp_step(requested)
    slot = {
        "direction": direction,
        "requested_distance_m": requested,
        "distance_m": distance,
        "clamped": abs(distance - requested) > 1e-9,
        "speed_mps": config.COMMAND_SPEED_MPS,
    }
    args = {"distance_m": distance, "speed_mps": config.COMMAND_SPEED_MPS}
    if direction == "backward":
        intent, say = "drive_backward", "好的，向后退 %d 厘米。" % _cm_text(distance)
        confidence = 0.95 if magnitude != config.COMMAND_DEFAULT_STEP_M else 0.9
    elif direction == "forward":
        intent, say = "drive_forward", "好的，向前走 %d 厘米。" % _cm_text(distance)
        confidence = 0.95 if magnitude != config.COMMAND_DEFAULT_STEP_M else 0.9
    else:
        intent, say = "drive_approach", "好的，我靠近一点，大约 %d 厘米。" % _cm_text(distance)
        confidence = 0.9
    return _result(intent, slot, confidence, skill="drive_distance", args=args,
                   say=say, requires_motion=True, safety=_safety_drive())


class CommandParser:
    """口令解析器：`parse()` 解析，`review()` 审查，`parse_command()` 一步到位。"""

    def parse(self, text):
        """中文文本 -> 意图 dict（不看安全闸门，拒绝与否交给 review）。"""
        raw = "" if text is None else str(text)
        norm = _normalize(raw)
        compact = _compact(raw)

        if not compact:
            return _result("unknown", {"raw": raw}, 0.0, say="我没听到内容，再说一遍好吗。")

        # R3 / 优先级 1：含求停词，恒为 stop，且是减法动作
        hit = next((w for w in STOP_WORDS if w in compact), None)
        if hit:
            slot = {"raw": raw, "stop_word": hit, "preempt": True}
            return _result("stop", slot, 0.99, skill="drive_stop", args={},
                           say="收到，我保持原位。", requires_motion=False,
                           safety=_safety_stop())

        # 优先级 2：接触人手/身体 -> 安全审查必拒
        if _is_contact(raw):
            slot = {"raw": raw, "contact": True}
            return _result("contact_request", slot, 0.9,
                           say=REJECT_SAY["contact_with_human"],
                           requires_motion=True)

        # 优先级 2.5：澄清型提问（“是抬肩还是抬胳膊？”）-> 机器人做示范
        if any(w in compact for w in ("还是", "哪一个", "哪个", "示范", "演示",
                                      "怎么做", "怎么抬", "怎么举", "用哪个")):
            slot = {"raw": raw, "question": "clarify"}
            return _result("demo_request", slot, 0.85, skill="point_at",
                           args={"arm": "left", "target_body_part": "shoulder"},
                           say="我做一个给你看，照着这个幅度来。",
                           requires_motion=True,
                           safety=_safety_arm("point_target"))

        # 优先级 3：问答。先判“为什么”，再判“做得对吗/对不对”
        if any(w in compact for w in ("为什么", "为啥", "原因", "哪里错", "怎么改")):
            return _result("ask_why", {"raw": raw, "question": "why"}, 0.85,
                           say="我说明原因：先看左右是否对称，再看屈曲角。")

        feedback = any(w in compact for w in (
            "做得对吗", "做的对吗", "做得对不对", "做的对不对",
            "动作对不对", "动作对吗", "姿势对不对", "姿势对吗",
            "标准吗", "行不行", "做得怎么样", "做的怎么样"))
        if feedback or compact.strip("？?") in ("对吗", "对不对", "怎么样"):
            slot = {"raw": raw, "question": "feedback"}
            return _result("ask_feedback", slot, 0.9, skill="posture_eval",
                           args={"cam": 0, "person_index": 0},
                           say="我看看，再告诉你哪里要改。")

        # 优先级 4：自报动作（T-Pose / 深蹲 ...）
        for token, pose in POSE_WORDS:
            if token in compact:
                slot = {"raw": raw, "pose": pose, "pose_token": token}
                return _result("pose_claim", slot, 0.9, skill="posture_eval",
                               args={"cam": 0, "person_index": 0},
                               say=_POSE_SAY.get(pose, "收到，我按这个动作来评估。"))

        part, alias = _body_part(raw)
        side = _side(raw)

        # 优先级 5：机械臂“指向某部位”
        if part is not None and any(w in compact for w in
                                    ("指向", "指一下", "指指", "指着", "指到")):
            arm = side if side in ("left", "right") else "right"
            label = _joint_label(side, part)
            slot = {"raw": raw, "body_part": part, "body_part_cn": _PART_CN[part],
                    "side": side, "joint": label, "arm": arm,
                    "needs_resolve": ["target_xyz_base"]}
            args = {"arm": arm, "target_body_part": label}
            say = "好的，%s手先指向你的%s%s。" % (
                _SIDE_CN.get(arm, ""), _SIDE_CN.get(side, ""), _PART_CN[part])
            return _result("point_target", slot, 0.9, skill="point_target",
                           args=args, say=say, requires_motion=True,
                           safety=_safety_arm("point_target"))

        # 优先级 6：观察类“看我的左肘”
        if part is not None and "看" in compact and (
                "我的" in compact or "我" in compact or "一下" in compact):
            label = _joint_label(side, part)
            slot = {"raw": raw, "body_part": part, "body_part_cn": _PART_CN[part],
                    "side": side, "joint": label}
            say = "好的，我看你的%s%s。" % (_SIDE_CN.get(side, ""), _PART_CN[part])
            return _result("look_at_joint", slot, 0.88, skill="person_pose",
                           args={"cam": 0}, say=say)

        # 优先级 7：抬臂 / 放臂
        if any(w in compact for w in ("举起来", "抬起", "抬起来", "抬高", "举高")):
            side = side or "both"
            slot = {"raw": raw, "side": side,
                    "joint": _SHOULDER_JOINT,
                    "delta_deg": config.COMMAND_ARM_DELTA_DEG}
            args = {"arm": _ARM_INDEX[side], "joint": _SHOULDER_JOINT,
                    "delta_deg": config.COMMAND_ARM_DELTA_DEG}
            say = "好的，%s臂抬 %d 度，慢慢来。" % (
                _SIDE_CN[side], int(config.COMMAND_ARM_DELTA_DEG))
            return _result("arm_raise", slot, 0.9, skill="move_joint",
                           args=args, say=say, requires_motion=True,
                           safety=_safety_arm("move_joint"))

        if any(w in compact for w in ("放下来", "放下", "落下", "降下来", "放低")):
            side = side or "both"
            delta = -config.COMMAND_ARM_DELTA_DEG
            slot = {"raw": raw, "side": side, "joint": _SHOULDER_JOINT,
                    "delta_deg": delta}
            args = {"arm": _ARM_INDEX[side], "joint": _SHOULDER_JOINT,
                    "delta_deg": delta}
            say = "好的，%s臂放低 %d 度。" % (_SIDE_CN[side],
                                            int(config.COMMAND_ARM_DELTA_DEG))
            return _result("arm_lower", slot, 0.9, skill="move_joint",
                           args=args, say=say, requires_motion=True,
                           safety=_safety_arm("move_joint"))

        # 优先级 8：未知运动词（“往前跑”不能被当成向前走）
        unknown = next((w for w in UNKNOWN_MOTION_WORDS if w in compact), None)
        if unknown:
            slot = {"raw": raw, "unknown_motion": unknown}
            return _result("unknown", slot, 0.4,
                           say=REJECT_SAY["unknown_motion_word"],
                           requires_motion=True)

        # 优先级 9：底盘方向词。先判“退”，再判“前”，最后“靠近”
        if any(w in compact for w in ("退后", "后退", "往后", "向后", "退一", "退")):
            return _drive("backward", raw)
        if any(w in compact for w in ("向前", "往前", "前进", "往前走",
                                      "往前迈", "前进一步")):
            return _drive("forward", raw)
        if any(w in compact for w in ("靠近", "过来", "贴近", "走近")):
            return _drive("approach", raw)

        # 兜底：听不懂就当 unknown，绝不猜一个运动
        return _result("unknown", {"raw": raw}, 0.2,
                       say="这句我没听懂，可以说短一点吗。")

    def review(self, result):
        """安全审查：距离、接触、未知运动词、缺失技能/安全约束。"""
        result = dict(result or {})
        slot = result.get("slot") or {}

        reason = None
        if slot.get("unknown_motion"):
            reason = "unknown_motion_word"
        elif result.get("intent") == "contact_request":
            reason = "contact_with_human"
        elif result.get("requires_motion"):
            distance = abs(float(slot.get("requested_distance_m") or 0.0))
            if distance > config.COMMAND_MAX_STEP_M:
                reason = "distance_too_large"
            elif not result.get("skill"):
                reason = "missing_skill"
            elif not isinstance(result.get("safety"), dict):
                reason = "missing_safety"

        if reason is None and any(w in (result.get("say") or "")
                                  for w in config.FORBIDDEN_WORDS):
            reason = "forbidden_say"

        reviewed = dict(result)
        if reason is not None:
            reviewed["ok"] = False
            reviewed["reason"] = reason
            reviewed["requested_skill"] = result.get("skill")
            reviewed["skill"] = None
            reviewed["args"] = {}
            reviewed["requires_motion"] = False
            reviewed["say"] = REJECT_SAY.get(reason, REJECT_SAY["missing_skill"])
            return reviewed

        reviewed["ok"] = True
        reviewed["reason"] = None
        return reviewed

    def parse_command(self, text):
        """解析 + 审查，返回带 ok/reason 的最终结果。"""
        return self.review(self.parse(text))


def parse(text):
    """模块级便捷函数：只解析，不审查。"""
    return CommandParser().parse(text)


def review(result):
    """模块级便捷函数：审查一个解析结果。"""
    return CommandParser().review(result)


def parse_command(text):
    """模块级便捷函数：解析 + 审查。"""
    return CommandParser().parse_command(text)
