#!/usr/bin/env python3
"""Bounded motion smoke test: chassis rotate-in-place + left arm J1 nudge.
Lease secret is passed via X-Control-Lease on every mutating call.
"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
CTRL = "kimi-motion-test"
SECRET = None


def post(path, body, timeout=10):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def state_summary(tag):
    s = get("/api/status")
    arms = {a["side"]: [round(x, 2) for x in a["joints_deg"]] for a in s["arms"]}
    ch = s["chassis"]
    print("%s chassis(lin=%.2f ang=%.2f odom=%.3f,%.3f) leftJ=%s" % (
        tag, ch["lin_x"], ch["ang_z"], ch["odom_x"], ch["odom_y"], arms["left"]), flush=True)
    return s


def main():
    global SECRET
    s0 = get("/api/status")
    assert not s0["estop"], "estop active"
    print("lease before:", s0["lease"]["held"], flush=True)
    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    print("acquire:", r.get("ok"), r.get("error"), flush=True)
    if not r.get("ok"):
        return 1
    SECRET = r["lease"]
    try:
        state_summary("BEFORE")

        print("--- chassis rotate 0.3 rad/s x 2s ---", flush=True)
        for i in range(20):
            rr = post("/api/drive", {"lin": 0.0, "ang": 0.3})
            if i == 0:
                print("drive resp:", rr, flush=True)
            if i % 10 == 9:
                post("/api/lease/heartbeat", {})
            time.sleep(0.1)
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        time.sleep(0.5)
        state_summary("AFTER-ROT")

        st = get("/api/status")
        left = [a for a in st["arms"] if a["side"] == "left"][0]
        j0 = left["joints_deg"][0]
        tgt = round(j0 + 8.0, 2)
        print("--- left arm J1 %.2f -> %.2f ---" % (j0, tgt), flush=True)
        r = post("/api/arm/target", {"side": "left", "joint": 0, "deg": tgt})
        print("arm/target:", r.get("ok"), "lag_limited:", r.get("lag_limited"), flush=True)
        post("/api/lease/heartbeat", {})
        time.sleep(2.5)
        state_summary("AFTER-J1+8")
        r = post("/api/arm/target", {"side": "left", "joint": 0, "deg": round(j0, 2)})
        print("arm back:", r.get("ok"), flush=True)
        time.sleep(2.5)
        state_summary("RESTORED")
    finally:
        post("/api/drive", {"lin": 0.0, "ang": 0.0})
        r = post("/api/lease/release", {})
        print("release:", r, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
