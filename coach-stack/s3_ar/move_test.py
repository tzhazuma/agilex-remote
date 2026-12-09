#!/usr/bin/env python3
"""Bounded chassis move test with visual proof (before/after RealSense frames)."""
import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
S = None


def post(path, body):
    h = {"Content-Type": "application/json"}
    if S:
        h["X-Control-Lease"] = S
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                               headers=h, method="POST")
    try:
        return json.loads(urllib.request.urlopen(r, timeout=10).read().decode())
    except urllib.error.HTTPError as e:
        return {"HTTP": e.code}


def get(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=10).read().decode())


def grab(path, tries=25):
    for _ in range(tries):
        try:
            d = urllib.request.urlopen(BASE + "/frame?cam=12", timeout=25).read()
            if d[:2] == b"\xff\xd8":
                open(path, "wb").write(d)
                return len(d)
        except Exception:
            pass
        time.sleep(1.0)
    return 0


def main():
    global S
    acq = post("/api/lease/acquire", {"controller": "kimi-move4",
                                      "takeover": False})
    S = acq.get("lease")
    if not S:
        print("acquire failed:", acq)
        return 1
    try:
        print("err before:", get("/api/status")["chassis"]["error_code"])
        print("frame A bytes:", grab("/tmp/mv_a.jpg"))
        time.sleep(0.5)
        # 0.25 m/s for 1.6 s -> expect ~0.4 m displacement
        for i in range(16):
            post("/api/drive", {"lin": 0.25, "ang": 0.0})
            if i % 8 == 7:
                post("/api/lease/heartbeat", {})
            time.sleep(0.1)
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        time.sleep(0.8)
        print("frame B bytes:", grab("/tmp/mv_b.jpg"))
        c = get("/api/status")["chassis"]
        print("chassis err=%s odom=(%.3f,%.3f) lin=%.2f" %
              (c["error_code"], c["odom_x"], c["odom_y"], c["lin_x"]))
    finally:
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        post("/api/lease/release", {})
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
