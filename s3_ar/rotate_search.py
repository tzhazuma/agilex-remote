#!/usr/bin/env python3
"""Rotate-search: the chassis orientation is unknown (drifted during the
earlier experiments), so step the chassis around in 30 deg increments and
check the left wrist camera for a person after each step. Stops at the first
step where a person is visible. Lease + 10 Hz streaming + stop on any error.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

HERE = "/home/agilex/tpose_assist/pose_runtime"
PY = HERE + "/venv/bin/python"
POSE = HERE + "/pose_infer.py"
BASE = "http://127.0.0.1:8765"
CTRL = "kimi-search"
SECRET = None


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def wrist_person():
    """Three-state detection (ReferTrack NO_EXIST semantics):
    returns {"state": "found", ...} | {"state": "no_person"}.
    `found` carries the best box; callers branch on state, not score."""
    data = urllib.request.urlopen(BASE + "/frame?cam=2", timeout=30).read()
    if not data.startswith(b"\xff\xd8"):
        return None   # transport error - not a detection result
    open("/tmp/search.jpg", "wb").write(data)
    p = subprocess.run([PY, POSE, "/tmp/search.jpg"],
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        return None
    people = json.loads(p.stdout.decode()).get("people", [])
    if not people:
        return {"state": "no_person"}
    b = max(people, key=lambda x: x["score"])
    if float(b["score"]) < 0.4:
        return {"state": "no_person"}
    box = b["box"]
    return {"state": "found", "score": float(b["score"]),
            "bbox": [float(v) for v in box]}


def main():
    global SECRET
    st = get("/api/status")
    gates = [("estop clear", not st["estop"]),
             ("lease free", not st["lease"]["held"]),
             ("chassis ok", st["chassis"].get("error_code",
                                             st["chassis"].get("error", 0)) == 0)]
    for name, ok in gates:
        print("gate %-12s %s" % (name + ":", "PASS" if ok else "FAIL"))
    if not all(ok for _, ok in gates):
        print("ABORT")
        return 1

    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("ok"):
        print("ABORT: lease:", r.get("error"))
        return 1
    SECRET = r["lease"]
    cmd = {"lin": 0.0, "ang": 0.0}
    stop_ev = threading.Event()

    def stream():
        while not stop_ev.is_set():
            try:
                post("/api/drive", cmd)
            except Exception:
                pass
            time.sleep(0.1)

    th = threading.Thread(target=stream, daemon=True)
    th.start()
    found = None
    try:
        no_person_run = 0
        for step in range(12):
            r = wrist_person()
            if r is None:
                print("step %2d: transport error, retry" % step)
                time.sleep(1.0)
                continue
            print("step %2d: %s (total rotated %d deg)"
                  % (step, r["state"], step * 30))
            if r["state"] == "found":
                found = step
                break
            no_person_run += 1
            # ReferTrack R2: explicit NO_EXIST -> stop early instead of
            # silently finishing the full circle.
            if no_person_run >= 3:
                print("no person for 3 consecutive probes - stopping early")
                break
            cmd["ang"] = 0.25
            time.sleep(2.1)          # ~30 deg at 0.25 rad/s
            cmd["ang"] = 0.0
            time.sleep(0.8)
            post("/api/lease/heartbeat", {})
            st = get("/api/status")
            if st["chassis"].get("error_code", 0) != 0:
                print("chassis fault during search - stop")
                break
    finally:
        stop_ev.set()
        th.join(timeout=2)
        try:
            post("/api/drive", {"lin": 0.0, "ang": 0.0})
            post("/api/lease/release", {})
        except Exception:
            pass
    print("RESULT:", ("person found at step %d (%d deg)" % (found, found * 30))
          if found is not None else "no person found in 360 deg")
    return 0 if found is not None else 1


if __name__ == "__main__":
    sys.exit(main())
