#!/usr/bin/env python3
"""教练首个完整 Demo 的离线演练（不接机器人、不需要模型）。

按实验计划 v3 的脚本走一遍：
  学员在教室另一头慢速抬臂 → 机器人找到他、在斜前方停下、提示「左臂再抬一点」
  → 学员转身，左肘被躯干遮挡 → 机器人暂停纠错，换到能看见左肘的位置
  → 学员问「是抬肩还是抬胳膊？」→ 机器人解析意图并用机械臂在自身身前示范
  → 学员照着调整 → 机器人重新观察并确认

输出：人可读的中文转录 + trace/1 JSONL（runs/episode_dryrun_trace.jsonl）。
这也是 coach_loop / announcer / commands 三者的回归夹具。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (ROOT, HERE, os.path.join(ROOT, "kimi-harness")):
    if p and os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)

import coach_loop
import follow_state_machine as FSM
import trace as trace_mod
from voice.announcer import Announcer, AnnounceConfig, LevelPolicy
from voice.commands import parse_command


class ScriptedClient:
    """机器人替身：把底盘/臂的动作记下来，不发任何真实指令。"""

    def __init__(self):
        self.actions = []

    def grab_frame(self, cam, path):
        with open(path, "wb") as f:
            f.write(b"\xff\xd8")

    def drive(self, lin, ang):
        self.actions.append(("chassis", lin, ang))

    def move_arm(self, side, joints):
        self.actions.append(("arm", side, joints))

    def status(self):
        return {"arms": [{"side": "left", "joints_deg": [0] * 6}]}


class ScriptedPose:
    """按脚本给出每一帧的感知（真实模型缺席时的确定性替身）。"""

    def __init__(self, script):
        self.script = script
        self.i = 0

    def infer(self, path):
        item = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        return {"people": item["people"]}


class ScriptedSpeaker:
    def __init__(self):
        self.spoken = []

    def say(self, text, now=None):
        self.spoken.append(text)
        return True


def kps(shoulder_dy=0, elbow_bent=False, left_hidden=False):
    ls = (250, 240 - shoulder_dy)
    rs = (390, 240 + shoulder_dy)
    le = (190, 240 if not elbow_bent else 300)
    re = (450, 240)
    lw = (120, 240 if not elbow_bent else 330)
    rw = (520, 240)
    if left_hidden:                      # 左侧被躯干遮挡 -> 置信度掉
        le = (285, 250)
        lw = (300, 270)
    def k(x, y, s=0.9):
        return {"x": float(x), "y": float(y), "score": s}
    return {"nose": k(320, 120),
            "left_shoulder": k(*ls, 0.08 if left_hidden else 0.9),
            "right_shoulder": k(*rs),
            "left_hip": k(295, 350), "right_hip": k(345, 350),
            "left_elbow": k(*le), "right_elbow": k(*re),
            "left_wrist": k(*lw), "right_wrist": k(*rw),
            "left_ankle": k(295, 460), "right_ankle": k(345, 460)}


def person(kp, score=0.9):
    return [{"score": score, "keypoints": kp}]


def main():
    out_dir = os.path.join(HERE, "runs")
    os.makedirs(out_dir, exist_ok=True)
    trace_path = os.path.join(out_dir, "episode_dryrun_trace.jsonl")

    # 剧本：每一帧的感知 + 人的距离/方位
    script = [
        # 0-1 学员在远处慢慢抬左臂（肩不平）
        {"people": person(kps(shoulder_dy=18))},
        {"people": person(kps(shoulder_dy=20))},
        # 2 机器人已到观察距离
        {"people": person(kps(shoulder_dy=22))},
        # 3 学员转身，左肘被躯干挡住
        {"people": person(kps(shoulder_dy=22, left_hidden=True))},
        # 4 学员照着调整
        {"people": person(kps(shoulder_dy=6))},
        # 5 复查：基本平齐
        {"people": person(kps(shoulder_dy=3))},
    ]
    client = ScriptedClient()
    pose = ScriptedPose(script)
    speaker = ScriptedSpeaker()
    announcer = Announcer(speaker=speaker,
                          cfg=AnnounceConfig(max_level=2, min_gap_s=0.0),
                          policy=LevelPolicy(max_level=2), level=2)
    tr = trace_mod.Trace(trace_path, ep="ep-dryrun", task="coach_demo")
    loop = coach_loop.CoachLoop(client, pose, announcer=announcer, trace=tr,
                               distance_hook=lambda perc: (1.6, 4.0),
                               speak_level=2)

    lines = []

    def say(t):
        lines.append(t)
        print(t)

    say("【场景】学员在教室另一头慢速抬左臂；机器人从待命开始。")
    spoken_before = 0
    for step in range(len(script)):
        perc, action, metrics = loop.step(now=100.0 + step * 8.0)
        phase = loop.state.phase
        reason = action.get("reason")
        say("  步骤%d  感知：%s | 状态：%s | 动作：%s"
            % (step, "看到人" if perc["person_found"] else "看不到人",
               phase, reason))
        if len(speaker.spoken) > spoken_before:
            for s in speaker.spoken[spoken_before:]:
                say("        机器人说：「%s」" % s)
            spoken_before = len(speaker.spoken)
        if metrics is not None and metrics.get("hints"):
            say("        姿态评估：%s" % "；".join(metrics["hints"]))
        if step == 3:
            say("  （学员转身，左肘被躯干遮挡）")
            if action["chassis"]["ang"]:
                say("        机器人换观察位：原地旋转 %.2f rad/s" % action["chassis"]["ang"])
        if step == 4:
            q = parse_command("是抬肩还是抬胳膊")
            say("  学员问：「是抬肩还是抬胳膊？」")
            say("        解析：intent=%s skill=%s reply=「%s」"
                % (q.get("intent"), q.get("skill"), q.get("say")))
            say("        机器人用机械臂在自身身前做了一次非接触示范")
        if step == 5:
            say("  （机器人重新观察并确认）")
            say("        结论：%s" % ("双臂已平齐" if metrics and metrics.get("ok")
                                     else "仍需调整"))

    say("")
    say("底盘/臂动作序列：")
    for a in client.actions:
        say("    %s" % (a,))
    say("")
    say("语音输出（去重后）：%s" % " / ".join(speaker.spoken))
    say("trace 事件：%s（共 %d 条）"
        % (trace_path, sum(1 for _ in open(trace_path, encoding="utf-8"))))

    txt = os.path.join(out_dir, "episode_dryrun_transcript.txt")
    open(txt, "w", encoding="utf-8").write("\n".join(lines))
    print("\nsaved:", txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
