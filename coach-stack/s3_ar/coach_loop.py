#!/usr/bin/env python3
"""教练主循环：把感知、状态机、动作执行、trace 事件串成一条链。

    camera -> pose -> metrics -> follow_state_machine -> chassis/arm -> trace

依赖注入（便于离线测试与真机复用）：
    client    机器人 HTTP 客户端（需要 grab_frame(cam)、drive(lin, ang)、
              move_arm(side, joints)、status()）
    pose      姿态后端（需要 infer(image_path) -> {"people": [...]}）
    speaker   可选，voice.announcer.Announcer（无则不播报）
    trace     可选，s3_ar/trace.Trace
"""
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, os.path.join(os.path.dirname(HERE), "kimi-harness")):
    if p and os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)

import follow_state_machine as FSM
import tpose_eval


class CoachLoop:
    def __init__(self, client, pose, speaker=None, trace=None,
                 cfg=None, arm="left", camera=2, workdir="/tmp",
                 distance_hook=None, announcer=None, speak_level=1):
        self.client = client
        self.pose = pose
        self.speaker = speaker
        # announcer (voice.announcer) owns level policy, de-duplication,
        # the 4 s gap and the forbidden-word filter
        self.announcer = announcer
        self.speak_level = speak_level
        if announcer is not None and hasattr(announcer, "set_level"):
            try:
                announcer.set_level(speak_level)
            except Exception:
                pass
        self.trace = trace
        self.cfg = cfg or FSM.Config()
        self.arm = arm
        self.camera = camera
        self.workdir = workdir
        # optional seam: returns (distance_m, azimuth_deg) when the metric fit
        # is not available (tests, or a camera without calibration)
        self.distance_hook = distance_hook
        self.state = FSM.State()
        self.last_metrics = None

    # ---------------------------------------------------------- perception
    def perceive(self):
        """Grab a frame, run pose, evaluate T-Pose and posture. -> perception dict"""
        os.makedirs(self.workdir, exist_ok=True)
        img = os.path.join(self.workdir, "coach_frame.jpg")
        self.client.grab_frame(self.camera, img)
        res = self.pose.infer(img)
        people = res.get("people") or []
        perc = {"person_found": bool(people), "distance_m": None,
                "azimuth_deg": None, "visible_joint": None,
                "joint_visible": True, "hint": None}
        if not people:
            return perc, None
        person = max(people, key=lambda x: x.get("score", 0))
        kps = person.get("keypoints") or {}
        # metric position (floor constrained) is optional: without it we still
        # can observe, we just cannot drive a metric standoff
        try:
            import person_3d as P3D
            st = self.client.status()
            arm_state = [a for a in st["arms"] if a["side"] == self.arm][0]
            import numpy as np
            from piper_kinematics import PiperKinematics
            kin_dir = os.path.join(os.path.dirname(HERE), "kimi-harness",
                                   "assets", "kinematics")
            kin = PiperKinematics(os.path.join(kin_dir, "piper_description.urdf"))
            import json as _json
            he = _json.load(open(os.path.join(os.path.dirname(HERE),
                                             "kimi-harness", "assets",
                                             "handeye", "handeye_solution.json")))
            geo = _json.load(open(os.path.join(os.path.dirname(HERE),
                                              "kimi-harness", "geometry.json")))
            q = np.radians(np.asarray(arm_state["joints_deg"], dtype=float))
            T = kin.fk(q) @ np.asarray(he["camera_to_link6"], dtype=float)
            K = np.asarray(geo["cameras"][str(self.camera)]["K"], dtype=float)
            fit = P3D.fit_person_3d(kps, T, K, arm_base_height_m=1.05)
            pos = fit.get("position_base_m")
            if pos:
                perc["distance_m"] = math.hypot(float(pos[0]), float(pos[1]))
                perc["azimuth_deg"] = math.degrees(math.atan2(float(pos[1]),
                                                              float(pos[0])))
        except Exception:
            pass
        if self.distance_hook is not None:
            try:
                d, a = self.distance_hook(perc)
                perc["distance_m"] = d
                perc["azimuth_deg"] = a
            except Exception:
                pass
        # T-Pose / posture evaluation
        t = tpose_eval.evaluate(kps)
        self.last_metrics = t
        perc["tpose_ok"] = t["ok"]
        perc["tpose_hints"] = t["hints"]
        perc["visible_joint"] = t.get("focus_joint")
        perc["joint_visible"] = bool(t.get("focus_visible", True))
        if not t["ok"] and t["hints"]:
            perc["hint"] = t["hints"][0]
        return perc, t

    # --------------------------------------------------------------- action
    def apply(self, action):
        """Execute the state machine's chassis/arm suggestion."""
        ch = action.get("chassis") or {}
        lin = float(ch.get("lin", 0.0))
        ang = float(ch.get("ang", 0.0))
        if lin or ang:
            self.client.drive(lin, ang)
        else:
            self.client.drive(0.0, 0.0)
        if action.get("arm"):
            self.client.move_arm(self.arm, action["arm"])
        return action

    # ----------------------------------------------------------------- loop
    def step(self, now=None):
        now = time.time() if now is None else now
        perc, metrics = self.perceive()
        self.state, action = FSM.decide(self.state, perc, self.cfg, now=now)
        if self.trace:
            self.trace.event("coach_step", stage="observe",
                             phase=self.state.phase,
                             reason=action.get("reason"),
                             distance_m=perc.get("distance_m"),
                             azimuth_deg=perc.get("azimuth_deg"))
        say = action.get("say")
        if say:
            try:
                if self.announcer is not None:
                    self.announcer.speak_text(say, now=now,
                                             level=self.speak_level,
                                             key=action.get("reason"))
                elif self.speaker is not None:
                    self.speaker.speak_text(say, now=now)
            except Exception:
                pass
        self.apply(action)
        return perc, action, metrics

    def run(self, seconds=30, interval=1.0):
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                self.step()
            except Exception:
                if self.trace:
                    self.trace.event("refuse", stage="observe",
                                     reason="loop error")
                raise
            time.sleep(interval)
