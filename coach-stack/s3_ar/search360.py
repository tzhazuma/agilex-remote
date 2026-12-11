#!/usr/bin/env python3
"""360° 搜寻模块：边转边看，找到人立刻停。

之前的问题是「停-转-检测-停-转」：每一步都要等姿态模型跑完，机器人看起来
一动不动。这里把**检测放到后台线程**，底盘持续匀速旋转，检测和运动重叠，
所以机器人是连续在转的；一旦背景线程确认画面里有人，底盘立刻停住。

用法
    python3 search360.py                      # 找，找到就停
    python3 search360.py --cam 4 --ang 0.15   # 指定相机与角速度
    python3 search360.py --dry-run            # 只转不前进（本来就只转）
"""
import argparse
import json
import os
import shutil
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, "/home/agilex/tpose_assist/pose_runtime")

import tpose_walkup as W            # noqa: E402  (取帧 + 骨架质量门禁)
from robot_client import RobotClient  # noqa: E402

OUT = "/tmp/search360"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cam", type=int, default=4)
    ap.add_argument("--ang", type=float, default=0.15, help="角速度 rad/s")
    ap.add_argument("--max-s", type=float, default=60.0, help="最多扫多久")
    ap.add_argument("--no-move", action="store_true", help="只检测不转（调试用）")
    ap.add_argument("--dir", type=float, default=1.0,
                    help="转向方向：+1=逆时针（画面里人往右走，实测左转），-1=顺时针")
    ap.add_argument("--max-deg", type=float, default=360.0, help="最多转多少度")
    args = ap.parse_args()

    W.CAM = int(args.cam)
    os.makedirs(OUT, exist_ok=True)

    client = RobotClient(controller="kimi-search360", max_lin=0.0,
                         max_ang=max(0.25, args.ang))
    client.acquire()
    print("search360: cam=%d ang=%.2f rad/s (%.1f deg/s) max=%.0fs"
          % (args.cam, args.ang, args.ang * 57.2958, args.max_s), flush=True)

    found = threading.Event()
    hit = {}

    def detector():
        """后台线程：持续取帧 + 骨架校验，找到就置位。"""
        while not found.is_set():
            try:
                view = W.person_view()
            except Exception:
                view = None
            if view:
                hit["view"] = view
                hit["t"] = time.time()
                found.set()
                return
            time.sleep(0.05)

    t0 = time.time()
    det = threading.Thread(target=detector, daemon=True)
    det.start()
    last_beat = 0.0
    try:
        while not found.is_set() and time.time() - t0 < args.max_s:
            turned = (time.time() - t0) * args.ang * 57.2958
            if turned > args.max_deg:
                break
            if not args.no_move:
                client.drive(0.0, args.ang * (1.0 if args.dir >= 0 else -1.0))
            now = time.time()
            if now - last_beat > 3.0:
                last_beat = now
                print("   ...已转 %.0f° 仍在找" % ((now - t0) * args.ang * 57.2958),
                      flush=True)
            time.sleep(0.08)
    finally:
        try:
            client.drive(0.0, 0.0)
        except Exception:
            pass
        try:
            client.release()
        except Exception:
            pass

    turned = (time.time() - t0) * args.ang * 57.2958
    if found.is_set():
        view = hit.get("view") or {}
        shutil.copy("/tmp/walkup_view.jpg", os.path.join(OUT, "hit.jpg"))
        print("\n找到人：转了约 %.0f°，cx=%.0f h=%.0f h_kp=%s quality=%.2f"
              % (turned, view.get("cx", -1), view.get("h", -1),
                 view.get("h_kp"), view.get("quality", 0.0)), flush=True)
        print("帧: %s" % os.path.join(OUT, "hit.jpg"), flush=True)
        return 0
    print("\n扫了 %.0f° 也没找到人" % turned, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
