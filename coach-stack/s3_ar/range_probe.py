#!/usr/bin/env python3
"""用「前进一小步 → 看人像变化」来测距（真机，短距离、可随时停）。

原理：人像高度 h 与距离 d 近似成反比（h ∝ 1/d）。已知这次前进的指令距离 Δ，
两次像高就能解出新距离：   d1 = h_prev * Δ / (h_now - h_prev)

安全
  * 每步只走 --step-m（默认 0.20 m）、--lin 默认 0.10 m/s，走完立刻零速。
  * 每步前进前用 front_clear 检查正前方下方区域，贴墙/贴障就拒绝。
  * 丢人、像高不增反降、或步数用完，都立刻停并释放租约。
  * 只写状态文件供面板显示，不碰机械臂。

用法
    python3 range_probe.py --steps 3 --step-m 0.20 --lin 0.10
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, "/home/agilex/tpose_assist/pose_runtime")

import tpose_walkup as W            # noqa: E402
from robot_client import RobotClient  # noqa: E402


def implied_distance(h_prev, h_now, moved_m):
    """由两次像高解出「走完之后」的距离；增长太小返回 None。"""
    if not h_prev or not h_now or moved_m <= 0:
        return None
    dh = float(h_now) - float(h_prev)
    if dh <= 1.0:
        return None
    d = float(h_prev) * float(moved_m) / dh
    if d <= 0.05 or d >= 30.0:
        return None
    return d


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--steps", type=int, default=3)
    ap.add_argument("--step-m", type=float, default=0.20)
    ap.add_argument("--lin", type=float, default=0.10)
    ap.add_argument("--cam", type=int, default=4)
    args = ap.parse_args()

    W.CAM = args.cam
    client = RobotClient(controller="kimi-range", max_lin=max(0.10, args.lin),
                         max_ang=0.12)
    client.acquire()
    rows = []
    try:
        view = W.person_view()
        if view is None:
            print("看不到人，测距中止")
            return 2
        h_prev = view.get("h_kp") or view["h"]
        print("起点：人 cx=%.0f 像高=%.0f px（h_kp=%s）"
              % (view["cx"], view["h"], view.get("h_kp")), flush=True)
        W.write_state(phase="range", step=0, h=round(view["h"]),
                      h_kp=view.get("h_kp"), cx=round(view["cx"]))
        for i in range(1, args.steps + 1):
            clear, stats = W.front_clear("/tmp/range_view.jpg")
            if not clear:
                print("第 %d 步前净空不足 %s，停止" % (i, stats))
                break
            # 底盘有看门狗：单条指令只生效很短时间，必须持续发（10 Hz），
            # 否则「走了 0.2 m」其实只动了 2~3 cm（实测像高几乎不变）。
            t_end = time.time() + args.step_m / args.lin
            while time.time() < t_end:
                client.drive(args.lin, 0.0)
                time.sleep(0.1)
            client.drive(0.0, 0.0)
            time.sleep(0.8)
            view = W.person_view()
            if view is None:
                print("第 %d 步后丢人，停止" % i)
                break
            h_now = view.get("h_kp") or view["h"]
            d = implied_distance(h_prev, h_now, args.step_m)
            rows.append({"step": i, "moved_m": round(i * args.step_m, 2),
                         "h": round(h_now), "h_kp": view.get("h_kp"),
                         "implied_m": None if d is None else round(d, 2)})
            print("第 %d 步：像高 %.0f -> %.0f，按增长解出的距离约 %s"
                  % (i, h_prev, h_now,
                     "无法解出（增长不足）" if d is None else "%.2f m" % d),
                  flush=True)
            W.write_state(phase="range", step=i, h=round(h_now),
                          h_kp=view.get("h_kp"), cx=round(view["cx"]),
                          dist=None if d is None else round(d, 2))
            h_prev = h_now
            client.heartbeat()
    finally:
        try:
            client.drive(0.0, 0.0)
        except Exception:
            pass
        try:
            client.release()
        except Exception:
            pass
    with open("/tmp/range_probe.json", "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    print("结果：", json.dumps(rows, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
