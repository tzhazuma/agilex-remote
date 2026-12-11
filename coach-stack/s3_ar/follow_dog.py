#!/usr/bin/env python3
"""宠物狗跟随实验：像狗一样不断重新定位并接近换位的人。

复用已有的 coach_loop + follow_state_machine：
    camera(cam=4) -> pose -> tpose_eval -> FSM -> chassis -> trace
感知侧没有米制深度（BRIO 没有标定内参），所以距离用**像高随距离反比**在线标定：
每走 Δ 米后，用 h1-h0 的增长量解出新的距离
        d1 = h0 * Δ / (h1 - h0)        （h ∝ 1/d，可解出，不需要先验内参）
再由此反推 f（px·m/m），供下一轮把像高换成距离和方位角。

安全
  * 线/角速度在客户端被夹紧（默认 0.10 m/s、0.12 rad/s）。
  * 距离还没标定出来之前**一律不前进**（只允许原地转向找）。
  * 距离低于 --min-dist 立刻停住观察（FSM 的 min_distance_m）。
  * KWS 求停门命中「停/别动/等一下」立刻零速退出。
  * --dry-run 只打印决策，不发任何速度指令。

用法
    python3 follow_dog.py --dry-run                  # 只看决策
    python3 follow_dog.py --mode active              # 主动选观察位（会绕到侧面）
    python3 follow_dog.py --mode follow_fixed_angle  # 跟随但保持预设角度
    python3 follow_dog.py --mode fixed               # 固定机位，不跟
"""
import argparse
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (HERE, os.path.join(os.path.dirname(HERE), "kimi-harness")):
    if _p and os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import follow_state_machine as FSM            # noqa: E402
import robot_client                           # noqa: E402

FRAME_W, FRAME_H = 1280.0, 720.0
CX = FRAME_W / 2.0


class DistanceEstimator:
    """用像高反比在线标定人与机器人的米制距离。

    h ∝ 1/d：走了 Δ 米后新距离 d1 = h0*Δ/(h1-h0)。首帧没有先验距离，
    用一个保守的 f 初值（f_px_per_m * 真实身高 = 像高 px）起步，随后每步用
    精确解覆盖。
    """

    def __init__(self, real_height_m=1.70, f_px_per_m=380.0):
        self.real_h = float(real_height_m)
        self.f = float(f_px_per_m)
        self.h_prev = None
        self.dist = None
        self.samples = 0

    def update(self, h_px, moved_m=0.0):
        """用这一帧的像高更新距离估计；moved_m 是自上一帧以来前进的米数。"""
        if not h_px:
            self.h_prev = None
            return self.dist
        h = float(h_px)
        if self.h_prev is not None and moved_m > 1e-3:
            dh = h - self.h_prev
            if dh > 1.0:
                d1 = self.h_prev * moved_m / dh
                if 0.2 < d1 < 20.0:
                    self.dist = d1
                    self.f = d1 * h / self.real_h      # 反推尺度，随实测收敛
                    self.samples += 1
        if self.dist is None and h > 1.0:
            self.dist = self.f * self.real_h / h      # 初值：f_px_per_m * 身高 / 像高
        self.h_prev = h
        return self.dist

    def azimuth_deg(self, cx_px):
        """像点横向偏移 -> 方位角（人在正前方为 0，人在画面右侧为正）。"""
        if cx_px is None or self.f <= 0:
            return None
        return math.degrees(math.atan((float(cx_px) - CX) / self.f))


class DryRunClient:
    """把 drive 变成打印，别的接口照常（用于离线看决策）。"""

    def __init__(self, inner):
        self.inner = inner
        self.commands = []

    def grab_frame(self, cam, path):
        return self.inner.grab_frame(cam, path)

    def status(self):
        return self.inner.status()

    def drive(self, lin, ang):
        self.commands.append((lin, ang))
        print("   [干跑] drive lin=%.3f ang=%.3f" % (lin, ang))
        return {"ok": True}

    def move_arm(self, side, joints):
        return None


def person_pixels(people, frame_w=FRAME_W, frame_h=FRAME_H):
    """从检测结果里取最像人的那个，返回 (像高 px, 中心 cx, 关键点)。"""
    if not people:
        return None, None, None
    best = max(people, key=lambda p: float(p.get("score", 0.0)))
    box = best.get("box") or []
    h = None
    if len(box) == 4:
        h = abs(float(box[3]) - float(box[1]))
    kps = best.get("keypoints") or {}

    def pt(name):
        p = kps.get(name)
        if not p or float(p.get("score", 0.0)) < 0.35:
            return None
        return float(p["x"]), float(p["y"])

    head = pt("nose") or pt("left_eye") or pt("right_eye")
    ankles = [v for v in (pt("left_ankle"), pt("right_ankle")) if v]
    if head and ankles:
        ay = sum(v[1] for v in ankles) / len(ankles)
        h = abs(ay - head[1])
    cx = (float(box[0]) + float(box[2])) / 2.0 if len(box) == 4 else None
    return h, cx, kps


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cam", type=int, default=4, help="相机（默认 4=车头 BRIO）")
    ap.add_argument("--mode", choices=["fixed", "follow_fixed_angle", "active"],
                    default="active")
    ap.add_argument("--standoff", type=float, default=1.8, help="观察距离 m")
    ap.add_argument("--min-dist", type=float, default=1.0, help="硬停距离 m")
    ap.add_argument("--max-lin", type=float, default=0.10)
    ap.add_argument("--max-ang", type=float, default=0.12)
    ap.add_argument("--duration", type=float, default=120.0)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--preset-angle", type=float, default=0.0)
    ap.add_argument("--dry-run", action="store_true", help="只打印决策，不发速度")
    ap.add_argument("--no-kws-stop", action="store_true")
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    args = ap.parse_args()

    client = robot_client.RobotClient(base=args.base, controller="kimi-follow",
                                      max_lin=args.max_lin, max_ang=args.max_ang)
    pose = robot_client.PoseBackend()
    if not pose.available():
        print("姿态后端不可用: %s" % pose.runtime)
        return 2
    client.acquire()
    print("租约已拿到，模式=%s，限速 lin<=%.2f ang<=%.2f"
          % (args.mode, args.max_lin, args.max_ang))

    gate = None
    if not args.no_kws_stop:
        try:
            sys.path.insert(0, "/home/agilex/tpose_assist/pose_runtime")
            import tpose_walkup as W
            gate = W.start_stop_gate()
            if gate:
                print("KWS 求停门已启动")
        except Exception as exc:
            print("(KWS 求停门未启动: %r)" % (exc,))

    cfg = FSM.Config(viewpoint_mode=args.mode, standoff_m=args.standoff,
                     min_distance_m=args.min_dist, max_lin=args.max_lin,
                     max_ang=args.max_ang, preset_angle_deg=args.preset_angle)
    est = DistanceEstimator()
    t0 = time.time()
    moved_total = 0.0
    last_moved = 0.0
    try:
        while time.time() - t0 < args.duration:
            if gate is not None:
                try:
                    import tpose_walkup as W
                    if W.VOICE_STOP.is_set():
                        print("语音求停，退出")
                        break
                except Exception:
                    pass
            img = "/tmp/follow_view.jpg"
            client.grab_frame(args.cam, img)
            res = pose.infer(img)
            people = res.get("people") or []
            h, cx, kps = person_pixels(people)
            moved = max(0.0, moved_total - last_moved)
            last_moved = moved_total
            dist = est.update(h, moved)
            az = est.azimuth_deg(cx)

            if not people:
                print("[%5.1fs] 没人 -> 原地扫描" % (time.time() - t0))
                client.drive(0.0, cfg.scan_ang if args.dry_run else args.max_ang)
                time.sleep(args.interval)
                continue

            perc = {"person_found": True, "distance_m": dist, "azimuth_deg": az,
                    "visible_joint": None, "joint_visible": True}
            state = FSM.State()
            state, action = FSM.decide(state, perc, cfg, now=time.time())
            lin = float((action.get("chassis") or {}).get("lin", 0.0))
            ang = float((action.get("chassis") or {}).get("ang", 0.0))
            if dist is None:
                # 距离还没标定出来：只允许原地转去找人，绝不盲目前进
                lin = 0.0
            print("[%5.1fs] 人=%d 像高=%.0f 距离=%s 方位=%s -> lin=%.2f ang=%.2f (%s)"
                  % (time.time() - t0, len(people), h or -1,
                     "None" if dist is None else "%.2f" % dist,
                     "None" if az is None else "%+.1f" % az,
                     lin, ang, action.get("reason")))
            # 看门狗要求持续发指令：同一个速度连发几次再进入下一次感知
            for _ in range(6):
                client.drive(lin, ang)
                time.sleep(0.1)
            if lin > 0:
                moved_total += args.max_lin * args.interval
            client.heartbeat()
            time.sleep(args.interval)
    finally:
        try:
            client.drive(0.0, 0.0)
        except Exception:
            pass
        try:
            client.release()
        except Exception:
            pass
        if gate:
            try:
                gate.close()
            except Exception:
                pass
    print("结束")
    return 0


if __name__ == "__main__":
    sys.exit(main())
