#!/usr/bin/env python3
"""宠物狗跟随 + 观察位策略 状态机（纯逻辑，可离线测试）。

三个对照条件（对应研究设计）：
  fixed              固定机位：原地观察，人换位也不跟
  follow_fixed_angle 跟随但保持预设角度：人换位后跟过去，但观察角度不变
  active             主动选观察位：按当前要判的关节决定原地等 / 换到侧面 / 请人转一点

感知输入（每周期喂进来）：
  person_found   bool          腕相机是否检出人
  distance_m     float|None    人到机器人的米制距离（None=未知）
  azimuth_deg    float|None    人在机器人正前方为 0，左正负（来自 person_3d 的 facing/位置）
  visible_joint  str|None      当前要判断的关节（如 "left_elbow"）
  joint_visible  bool          该关节此刻是否可见（被躯干遮挡=False）

输出：下一周期的动作指令（底盘线/角速度、机械臂是否动作、话术建议）。
"""
from dataclasses import dataclass, field

IDLE = "idle"
FIND = "find"
APPROACH = "approach"
OBSERVE = "observe"
RECOVER = "recover"


@dataclass
class Config:
    viewpoint_mode: str = "active"     # fixed | follow_fixed_angle | active
    standoff_m: float = 1.8            # 观察距离
    min_distance_m: float = 1.0        # 硬停距离（气泡之外再留余量）
    max_lin: float = 0.25               # 安全限速（与遥控器一致）
    max_ang: float = 0.3
    scan_ang: float = 0.25              # 找人时的原地转速
    lost_patience: int = 3              # 连续丢失几帧判为跟丢
    min_gap_s: float = 4.0              # 两次提示的最小间隔
    preset_angle_deg: float = 0.0       # follow_fixed_angle 的预设方位


@dataclass
class State:
    phase: str = IDLE
    lost_count: int = 0
    last_hint_s: float = 0.0
    hint_count: int = 0
    viewpoint: str = "front"            # front | side_left | side_right
    notes: list = field(default_factory=list)


def decide(state, perception, cfg, now=0.0):
    """Return (state, action dict). Never raises."""
    found = bool(perception.get("person_found"))
    dist = perception.get("distance_m")
    az = perception.get("azimuth_deg")
    joint = perception.get("visible_joint")
    joint_ok = perception.get("joint_visible", True)

    if not found:
        state.lost_count += 1
        if state.phase == IDLE:
            state.phase = FIND          # start scanning immediately
        elif state.lost_count >= cfg.lost_patience and state.phase != FIND:
            state.phase = FIND
        if state.phase == FIND:
            return state, {"chassis": {"lin": 0.0, "ang": cfg.scan_ang},
                           "arm": None, "say": None,
                           "reason": "lost -> scan for the person"}
        return state, {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None,
                       "say": None, "reason": "person not visible, hold"}
    state.lost_count = 0

    # --- person visible: decide where to be and what to do ---
    if dist is not None and dist < cfg.min_distance_m:
        state.phase = OBSERVE
        return state, {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None,
                       "say": None, "reason": "too close, stop and observe"}

    if state.phase in (IDLE, FIND, RECOVER):
        if dist is not None and dist <= cfg.standoff_m:
            # already within the observation distance: observe, do not creep
            state.phase = OBSERVE
        else:
            state.phase = APPROACH
            ang = 0.0
            if az is not None:
                ang = max(-cfg.max_ang, min(cfg.max_ang, az * 0.05))
            return state, {"chassis": {"lin": cfg.max_lin, "ang": ang},
                           "arm": None, "say": None,
                           "reason": "approach the person (%.2f m)" % (dist or -1)}

    if state.phase == APPROACH:
        if dist is not None and dist <= cfg.standoff_m:
            state.phase = OBSERVE
            return state, {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None,
                           "say": None, "reason": "standoff reached (%.2f m)" % dist}
        ang = 0.0
        if az is not None:
            ang = max(-cfg.max_ang, min(cfg.max_ang, az * 0.05))
        return state, {"chassis": {"lin": cfg.max_lin, "ang": ang}, "arm": None,
                       "say": None, "reason": "closing in"}

    # OBSERVE
    if joint and not joint_ok:
        # the joint we must judge is occluded -> viewpoint strategy differs
        if cfg.viewpoint_mode == "fixed":
            return state, {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None,
                           "say": "我看不清你的%s，能转一下身吗" % joint,
                           "reason": "occluded but viewpoint is fixed"}
        if cfg.viewpoint_mode == "follow_fixed_angle":
            # follow the person but keep the preset observation angle
            lin = 0.0
            ang = 0.0
            if az is not None:
                ang = max(-cfg.max_ang, min(cfg.max_ang,
                                             (az - cfg.preset_angle_deg) * 0.05))
            return state, {"chassis": {"lin": lin, "ang": ang}, "arm": None,
                           "say": None,
                           "reason": "occluded: follow but keep preset angle"}
        # active: pick a new viewpoint (step to the side) or ask the human
        if state.viewpoint == "front" and az is not None and abs(az) < 25:
            state.viewpoint = "side_right" if (az >= 0) else "side_left"
            return state, {"chassis": {"lin": 0.0, "ang": 0.3 if state.viewpoint == "side_right" else -0.3},
                           "arm": None, "say": "我换个位置看看",
                           "reason": "active: step aside to see %s" % joint}
        return state, {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None,
                       "say": "还是被挡住了，能稍微转一下吗",
                       "reason": "active: ask the person to turn"}

    # joint visible and we are in OBSERVE -> optionally emit a hint
    action = {"chassis": {"lin": 0.0, "ang": 0.0}, "arm": None, "say": None,
              "reason": "observing"}
    if perception.get("hint") and (now - state.last_hint_s) >= cfg.min_gap_s:
        state.last_hint_s = now
        state.hint_count += 1
        action["say"] = perception["hint"]
        action["reason"] = "hint #%d" % state.hint_count
    return state, action
