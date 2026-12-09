#!/usr/bin/env python3
"""Bounded chassis move test using the wrist camera (cam2) for visual proof,
plus a diagnostic of the cam12 (RealSense) hub."""
import json
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8765"
MON = "http://127.0.0.1:8774"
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


def grab(url, path, tries=12):
    for _ in range(tries):
        try:
            d = urllib.request.urlopen(url, timeout=20).read()
            if d[:2] == b"\xff\xd8":
                open(path, "wb").write(d)
                return len(d)
        except Exception:
            pass
        time.sleep(1.0)
    return 0


def main():
    global S
    st = get("/api/status")
    print("status hubs:", json.dumps(st.get("recorder", {}).get("hubs", []),
                                     ensure_ascii=False)[:400])
    acq = post("/api/lease/acquire", {"controller": "kimi-move5",
                                      "takeover": False})
    S = acq.get("lease")
    if not S:
        print("acquire failed:", acq)
        return 1
    try:
        print("err before:", get("/api/status")["chassis"]["error_code"])
        print("wrist A bytes:", grab(BASE + "/frame?cam=2", "/tmp/mv_w_a.jpg"))
        print("brio  A bytes:", grab(MON + "/brio.jpg", "/tmp/mv_b_a.jpg"))
        time.sleep(0.5)
        for i in range(16):
            post("/api/drive", {"lin": 0.25, "ang": 0.0})
            if i % 8 == 7:
                post("/api/lease/heartbeat", {})
            time.sleep(0.1)
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        time.sleep(0.8)
        print("wrist B bytes:", grab(BASE + "/frame?cam=2", "/tmp/mv_w_b.jpg"))
        print("brio  B bytes:", grab(MON + "/brio.jpg", "/tmp/mv_b_b.jpg"))
        c = get("/api/status")["chassis"]
        print("chassis err=%s odom=(%.3f,%.3f)" % (c["error_code"], c["odom_x"],
                                                   c["odom_y"]))
    finally:
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        post("/api/lease/release", {})
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
