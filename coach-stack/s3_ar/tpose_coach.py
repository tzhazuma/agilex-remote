#!/usr/bin/env python3
"""T 字型教练（只说话，不动底盘）：看着人，实时用语音指出胳膊哪里不平。

流程
  1. 每隔 --interval 秒取一帧（默认 cam=4 车头 BRIO，也可喂本地图片做离线评测）。
  2. 跑 2D 姿态后端（YOLOX + RTMPose，机器人本机 CPU），用 posture_rules 评估。
  3. 用 T 字型指标（手臂相对肩线的抬起角）决定一句中文提示：
     哪只手臂偏高/偏低、要抬高还是要放低、还是已经平了。
  4. 用本机 TTS 播报；默认干跑只打印，--execute 才真的出声。

安全
  * 全程不碰底盘：没有任何 /api/drive 调用，只用摄像头和扬声器。
  * KWS 求停门开着，命中「停/别动/等一下」立刻退出。
  * 播报前 mute KWS，避免自己的声音触发求停。

用法
    python3 tpose_coach.py                          # 干跑，只打印
    python3 tpose_coach.py --execute                # 真说话
    python3 tpose_coatch.py --image-path x.jpg      # 用本地帧离线评测（不取相机）
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import tpose_walkup as W  # noqa: E402  (复用取帧 / TTS / KWS 求停门)

POSE_RUNTIME = os.environ.get("POSE_RUNTIME", "/home/agilex/tpose_assist/pose_runtime")
PY = os.path.join(POSE_RUNTIME, "venv", "bin", "python")
POSE = os.path.join(POSE_RUNTIME, "pose_infer.py")

TOLERANCE_DEG = 10.0
LEVEL_PHRASE = "很好，双臂已经平举了，保持住"

# 抬 / 放低的中文说法；side 是画面里的人体左右（解剖学左右）
PHRASES = {
    ("left", "up"): "左臂再抬高一点",
    ("right", "up"): "右臂再抬高一点",
    ("left", "down"): "左臂再放低一点",
    ("right", "down"): "右臂再放低一点",
    ("left", "open"): "左臂向外展开一点",
    ("right", "open"): "右臂向外展开一点",
}


def choose_phrase(arms, tol=TOLERANCE_DEG):
    """根据两条手臂的抬起角选一句提示。

    `arms` 是 {side: {"deg": 带符号抬起角, "crosses_body": bool}}。
    返回 (句子, 说明)；没有可用信息时句子为 None。
    """
    usable = {s: v for s, v in (arms or {}).items() if v and v.get("deg") is not None}
    if not usable:
        return None, "no usable arm angles"
    for side, info in usable.items():
        if info.get("crosses_body"):
            return PHRASES[(side, "open")], "%s arm crosses the body line" % side
    off = {s: v for s, v in usable.items() if abs(float(v["deg"])) > tol}
    if not off:
        return LEVEL_PHRASE, "level"
    side = max(off, key=lambda s: abs(float(off[s]["deg"])))
    deg = float(off[side]["deg"])
    direction = "up" if deg < 0 else "down"
    return PHRASES[(side, direction)], "%s arm off by %.1f deg" % (side, deg)


def arms_from_metrics(metrics):
    """从 posture_rules 的指标里取出两臂的抬起角。"""
    out = {}
    for m in metrics or []:
        if m.get("metric") != "arm_elevation_vs_shoulder_deg":
            continue
        side = m.get("side")
        if side is None:
            continue
        out[side] = {"deg": float(m.get("signed_elevation_deg", 0.0)),
                     "crosses_body": bool(m.get("arm_crosses_body"))}
    return out


def evaluate_frame(image_path):
    """跑 2D 姿态后端 + 规则，返回 (metrics, notes, count)。"""
    if not (os.path.exists(PY) and os.path.exists(POSE)):
        return None, ["pose runtime not installed at %s" % POSE_RUNTIME], 0
    import subprocess
    try:
        p = subprocess.run([PY, POSE, image_path,
                            "--score-thr", str(W.SCORE_THR),
                            "--min-box", str(W.MIN_BOX)],
                           capture_output=True, timeout=120)
    except Exception as exc:
        return None, ["pose backend failed: %r" % (exc,)], 0
    if p.returncode != 0:
        return None, ["pose backend exited %d: %s" % (p.returncode,
                                                      p.stderr.decode()[-200:])], 0
    try:
        res = json.loads(p.stdout.decode())
    except Exception as exc:
        return None, ["pose backend returned non-json: %r" % (exc,)], 0
    people = res.get("people") or []
    if not people:
        return [], ["no person detected in this frame"], 0
    try:
        sys.path.insert(0, "/home/agilex/tpose_assist/kimi_harness")
        import posture_rules as PR
    except Exception as exc:
        return None, ["posture_rules unavailable: %r" % (exc,)], len(people)
    ev = PR.evaluate(people[0].get("keypoints", {}), roll_deg=0.0)
    return ev.get("metrics", []), ev.get("notes", []), len(people)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--execute", action="store_true", help="真的出声（默认只打印）")
    ap.add_argument("--cam", type=int, default=4, help="相机号（默认 4=车头 BRIO）")
    ap.add_argument("--image-path", default=None, help="用本地图片代替取相机")
    ap.add_argument("--interval", type=float, default=2.0, help="两轮之间的间隔秒数")
    ap.add_argument("--max-s", type=float, default=120.0, help="最长观察时间")
    ap.add_argument("--repeat-s", type=float, default=6.0, help="同一句提示的最小重复间隔")
    ap.add_argument("--model-dir", default="/home/agilex/voice-models")
    ap.add_argument("--speak-once", action="store_true",
                    help="只判断一次并说一句就退出（离线评测用）")
    ap.add_argument("--no-kws-stop", action="store_true", help="不启动 KWS 求停门")
    args = ap.parse_args()

    W.CAM = int(args.cam)          # 与接近实验用同一个视角

    gate = None
    if not args.no_kws_stop:
        gate = W.start_stop_gate()
        if gate:
            print("KWS 求停门已启动（停 / 别动 / 等一下）")

    last_phrase = None
    last_spoke = 0.0
    t0 = time.time()
    try:
        while True:
            if gate is not None and W.VOICE_STOP.is_set():
                print("语音求停，结束")
                return 0
            if args.image_path:
                image = args.image_path
            else:
                image = W.fetch_frame("/tmp/coach_view.jpg")
                if image is None:
                    print("取帧失败")
                    return 2
            metrics, notes, count = evaluate_frame(image)
            if metrics is None:
                print("评估失败:", notes)
                return 2
            if count == 0:
                print("画面里没有人")
                if args.speak_once or args.image_path:
                    return 1
                time.sleep(args.interval)
                if time.time() - t0 > args.max_s:
                    print("超时")
                    return 2
                continue

            arms = arms_from_metrics(metrics)
            phrase, why = choose_phrase(arms)
            print("[%5.1fs] 人=%d  %s -> %s (%s)"
                  % (time.time() - t0, count, json.dumps(arms, ensure_ascii=False),
                     phrase, why))

            if phrase:
                now = time.time()
                if phrase != last_phrase or now - last_spoke > args.repeat_s:
                    if args.execute:
                        if gate:
                            try:
                                gate.mute_kws(3.0)
                            except Exception:
                                pass
                        res = W.say(phrase, model_dir=args.model_dir)
                        print("   TTS:", json.dumps(res, ensure_ascii=False)[:200])
                    else:
                        print("   [干跑] 会说: %s" % phrase)
                    last_phrase = phrase
                    last_spoke = now
            if phrase and phrase == LEVEL_PHRASE:
                print("已达到 T 字型，结束")
                return 0
            if args.speak_once or args.image_path:
                return 0
            time.sleep(args.interval)
            if time.time() - t0 > args.max_s:
                print("超时")
                return 2
    finally:
        if gate:
            try:
                gate.close()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
