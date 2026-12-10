#!/usr/bin/env python3
"""慢速转 180° 并逐步存帧：验证底盘到底转不转，同时留下画面供人工检查。
运行（机器人上）：
    ~/voice-venv/bin/python -u rotate_frames.py
边转 180° 边存帧（/tmp/sweep_XX.jpg），用于核对「底盘转了没有」与相机视野覆盖。
"""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
SEC = None


def post(path, body):
    h = {"Content-Type": "application/json"}
    if SEC:
        h["X-Control-Lease"] = SEC
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                               headers=h, method="POST")
    try:
        return urllib.request.urlopen(r, timeout=15).read().decode()
    except urllib.error.HTTPError as e:
        return "HTTP%s" % e.code


def grab(path):
    d = urllib.request.urlopen(BASE + "/frame?cam=4", timeout=25).read()
    if d.startswith(b"\xff\xd8"):
        open(path, "wb").write(d)
        return len(d)
    return 0


def pose():
    out = subprocess.run(["/home/agilex/tpose_assist/pose_runtime/venv/bin/python",
                           "/home/agilex/tpose_assist/pose_runtime/pose_infer.py",
                           "/tmp/sweep_last.jpg", "--score-thr", "0.15",
                           "--min-box", "20"], capture_output=True, timeout=120)
    try:
        d = json.loads(out.stdout.decode())
        ppl = []
        for p in d.get("people", []):
            b = p.get("box")
            if b:
                ppl.append((round((b[0] + b[2]) / 2), round(b[3] - b[1]),
                            round(float(p.get("score", 0)), 2)))
        return ppl
    except Exception:
        return []


acq = json.loads(post("/api/lease/acquire", {"controller": "kimi-sweep", "takeover": False}))
SEC = acq.get("lease")
print("lease", (SEC or "NONE")[:8], flush=True)
try:
    for i in range(10):
        grab("/tmp/sweep_%02d.jpg" % i)
        import shutil
        shutil.copy("/tmp/sweep_%02d.jpg" % i, "/tmp/sweep_last.jpg")
        print("step %d 帧已存, 检测到人: %s" % (i, pose()), flush=True)
        t0 = time.time()
        while time.time() - t0 < 0.349 / 0.12:   # 20 度 @ 0.12 rad/s
            post("/api/lease/heartbeat", {})
            post("/api/drive", {"lin": 0.0, "ang": 0.12})
            time.sleep(0.1)
        for _ in range(4):
            post("/api/drive", {"lin": 0.0, "ang": 0.0})
            time.sleep(0.1)
finally:
    for _ in range(5):
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        time.sleep(0.1)
    try:
        post("/api/lease/release", {})
    except Exception:
        pass
print("SWEEP_DONE")
