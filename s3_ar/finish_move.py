#!/usr/bin/env python3
"""Move the left arm to an absolute joint target with <=8 deg/waypoint steps,
playing continuation trajectories until the feedback actually arrives
(the server clamps any target >15 deg from the measured angle, so one traj
can leave the arm behind). Polls until err < 4 deg or 4 rounds.

Usage: finish_move.py J1 J2 J3 J4 J5 J6
"""
import json
import math
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
CTRL = "kimi-finish-move"
SECRET = None
MAX_STEP = 8.0
DT = 0.4


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def main():
    global SECRET
    target = [float(x) for x in sys.argv[1:7]]
    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("ok"):
        print("lease failed:", r.get("error"))
        return 1
    SECRET = r["lease"]
    try:
        for rnd in range(4):
            st = get("/api/status")
            arm = [a for a in st["arms"] if a["side"] == "left"][0]
            cur = [float(x) for x in arm["joints_deg"]]
            err = max(abs(t - c) for c, t in zip(cur, target))
            print("round %d: cur=%s err=%.2f" % (rnd, [round(x, 1) for x in cur], err))
            if err < 4.0:
                print("REACHED")
                return 0
            max_delta = max(abs(t - c) for c, t in zip(cur, target))
            n = max(2, int(math.ceil(max_delta / MAX_STEP)))
            steps = [[round(c + (t - c) * i / n, 2) for c, t in zip(cur, target)]
                     for i in range(1, n + 1)]
            r = post("/api/traj/load", {"side": "left", "name": "fm%d" % rnd,
                                        "points": steps, "dt": DT})
            if not r.get("ok"):
                print("load failed:", r.get("error"))
                return 1
            r = post("/api/traj/play", {"side": "left", "speed": 1.0})
            post("/api/lease/heartbeat", {})
            time.sleep(n * DT + 1.0)
        st = get("/api/status")
        arm = [a for a in st["arms"] if a["side"] == "left"][0]
        err = max(abs(t - c) for c, t in zip(arm["joints_deg"], target))
        print("FINAL err %.2f" % err)
        return 0 if err < 4.0 else 1
    finally:
        post("/api/lease/release", {})


if __name__ == "__main__":
    sys.exit(main())
