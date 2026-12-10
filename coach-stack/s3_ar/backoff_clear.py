#!/usr/bin/env python3
"""慢速倒车直到前方有净空。

判据：抓 BRIO 主视角帧，算「近处占画面比例」——
  - 画面纹理方差很小 / 大面积均匀亮色 -> 相机正贴着墙，继续倒
  - 画面里有明显结构（桌、椅、人、地面） -> 已有净空，停止
每步 0.3 m、速度 0.10 m/s，最大总倒车距离 --max-m（默认 1.5 m），
任何异常立即零速并释放租约。

运行（机器人上）：
    ~/voice-venv/bin/python -u backoff_clear.py --step-m 0.30 --speed 0.10 --max-m 1.5
每步停车重测 BRIO 画面下方纹理，确认前方有净空后才停止倒车。
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
CTRL = "kimi-backoff"
SECRET = None


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": "HTTP %s" % exc.code}


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def grab(path="/tmp/backoff_view.jpg"):
    d = urllib.request.urlopen(BASE + "/frame?cam=4", timeout=25).read()
    if not d.startswith(b"\xff\xd8"):
        return None
    open(path, "wb").write(d)
    return path


def view_stats(path):
    """用系统 python3(cv2) 估计画面结构：纹理标准差 + 近处占比。"""
    code = (
        "import cv2,numpy as np,json,sys\n"
        "img=cv2.imread(sys.argv[1])\n"
        "g=cv2.cvtColor(img,cv2.COLOR_BGR2GRAY)\n"
        "h,w=g.shape\n"
        "near=g[int(h*0.55):,:]\n"
        "std=float(near.std()); mean=float(near.mean())\n"
        "uniq=float(len(np.unique(near[::4,::4])))\n"
        "print(json.dumps({'std':round(std,1),'mean':round(mean,1),'uniq':round(uniq,1)}))\n"
    )
    try:
        p = subprocess.run(["python3", "-c", code, path], capture_output=True,
                           timeout=60)
        if p.returncode != 0:
            return None
        return json.loads(p.stdout.decode().strip())
    except Exception:
        return None


def main():
    global SECRET
    ap = argparse.ArgumentParser()
    ap.add_argument("--step-m", type=float, default=0.30)
    ap.add_argument("--speed", type=float, default=0.10)
    ap.add_argument("--max-m", type=float, default=1.5)
    args = ap.parse_args()

    st = get("/api/status")
    if st["lease"]["held"] or st.get("estop"):
        print("ABORT: lease held or estop")
        return 1
    acq = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    SECRET = acq.get("lease")
    if not SECRET:
        print("ABORT: lease:", acq)
        return 1
    print("lease OK, 倒车速度 %.2f m/s，步长 %.2f m，上限 %.2f m"
          % (args.speed, args.step_m, args.max_m))
    moved = 0.0
    try:
        for i in range(int(args.max_m / args.step_m) + 1):
            p = grab()
            stats = view_stats(p) if p else None
            print("  倒车前 %.2f m 画面: %s" % (moved, stats), flush=True)
            if stats is not None:
                # 近处区域纹理太少 -> 还贴着墙
                flat = stats["std"] < 12 and stats["uniq"] < 60
                if not flat:
                    print("  前方已有净空（纹理 std=%.1f, uniq=%d），停止倒车"
                          % (stats["std"], stats["uniq"]))
                    break
            t0 = time.time()
            while time.time() - t0 < args.step_m / args.speed:
                post("/api/lease/heartbeat", {})
                post("/api/drive", {"lin": -args.speed, "ang": 0.0})
                time.sleep(0.1)
            for _ in range(6):
                post("/api/drive", {"lin": 0.0, "ang": 0.0})
                time.sleep(0.1)
            moved += args.step_m
            print("  已倒车 %.2f m" % moved, flush=True)
    finally:
        for _ in range(6):
            post("/api/drive", {"lin": 0.0, "ang": 0.0})
            time.sleep(0.1)
        try:
            post("/api/lease/release", {})
        except Exception:
            pass
    print("BACKOFF_DONE 总倒车 %.2f m" % moved)
    return 0


if __name__ == "__main__":
    sys.exit(main())
