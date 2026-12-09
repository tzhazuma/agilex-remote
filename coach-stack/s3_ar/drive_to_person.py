#!/usr/bin/env python3
"""Drive the chassis toward the person visible in the global RealSense view
(cam12). Bearing-only visual homing: the RealSense has no base_link extrinsics,
so we centre the person in the image (rotate) then drive forward until the
person's bounding box reaches the target size (stop distance).

Phases:
  CALIBRATE - rotate briefly to learn the sign linking ang cmd to bearing
  ROTATE    - centre the person (|bearing| < 0.08)
  DRIVE     - lin 0.15 m/s forward with small bearing correction
              stop when bbox height >= h_target (seated ~200 px ~ 2 m)
              hard stop at h > 260 px (~1.5 m); stop on lost/timeout/fault

Safety: slow speed, person-size stop guard, watchdog stream at 10 Hz,
estop/lease/fault gates, max 45 s.
"""
import argparse
import json
import subprocess
import sys
import threading
import time
import urllib.request

HERE = "/home/agilex/tpose_assist/pose_runtime"
PY = HERE + "/venv/bin/python"
POSE = HERE + "/pose_infer.py"
BASE = "http://127.0.0.1:8765"
CTRL = "kimi-drive"
SECRET = None
ROOM_URL = BASE + "/frame?cam=12"
CX = 320.0
LIN = 0.15
ANG_GAIN = 0.35


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def drive(lin, ang):
    return post("/api/drive", {"lin": lin, "ang": ang})


def person_view(tmp="/tmp/drive_view.jpg"):
    try:
        data = urllib.request.urlopen(ROOM_URL, timeout=30).read()
    except Exception:
        return None
    if not data.startswith(b"\xff\xd8"):
        return None
    open(tmp, "wb").write(data)
    p = subprocess.run([PY, POSE, tmp], capture_output=True, timeout=120)
    if p.returncode != 0:
        return None
    people = json.loads(p.stdout.decode()).get("people", [])
    if not people:
        return None
    b = max(people, key=lambda x: x["score"])["box"]
    x1, y1, x2, y2 = float(b[0]), float(b[1]), float(b[2]), float(b[3])
    return {"cx": (x1 + x2) / 2.0, "h": y2 - y1, "w": x2 - x1}


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--h-target", type=float, default=200.0)
    ap.add_argument("--max-s", type=float, default=45.0)
    args = ap.parse_args()

    st = get("/api/status")
    gates = [("estop clear", not st["estop"]),
             ("lease free", not st["lease"]["held"]),
             ("chassis ok", st["chassis"].get("error_code", st["chassis"].get("error", 0)) == 0)]
    for name, ok in gates:
        print("gate %-12s %s" % (name + ":", "PASS" if ok else "FAIL"))
    if not all(ok for _, ok in gates):
        print("ABORT")
        return 1

    v = None
    for attempt in range(4):
        v = person_view()
        if v:
            break
        print("person not visible, retry %d/4" % (attempt + 1))
        time.sleep(2.0)
    if not v:
        print("ABORT: no person in the global view")
        return 1
    print("person at cx=%.0f h=%.0f (target h>=%.0f)" % (v["cx"], v["h"], args.h_target))

    if not args.execute:
        print("DRY-RUN: would centre then drive up to the person. --execute to move.")
        return 0

    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("ok"):
        print("ABORT: lease:", r.get("error"))
        return 1
    SECRET = r["lease"]
    t0 = time.time()
    hb = 0
    lost = 0
    sign = None
    done = "timeout"
    try:
        # --- robust sign calibration: rotate +0.25 and sample bearing 3x ---
        cmd = {"lin": 0.0, "ang": 0.25}
        stop_ev = threading.Event()
        def stream():
            while not stop_ev.is_set():
                try:
                    drive(cmd["lin"], cmd["ang"])
                except Exception:
                    pass
                time.sleep(0.1)
        th = threading.Thread(target=stream, daemon=True)
        th.start()
        b_start = (v["cx"] - CX) / CX
        samples = []
        for k in range(3):
            time.sleep(0.4)
            vv = person_view()
            if vv:
                samples.append((vv["cx"] - CX) / CX)
        cmd["ang"] = 0.0
        time.sleep(0.3)
        b_end = samples[-1] if samples else b_start
        sign = 1.0 if abs(b_end) <= abs(b_start) else -1.0
        print("calibrate: bearing %.2f -> %s, ang sign %.0f"
              % (b_start, ", ".join("%.2f" % s for s in samples) or "lost", sign))

        # --- probe: does forward make the person bigger? (camera may face rear)
        if v is None:
            v = person_view()
        if v is None:
            for _ in range(3):
                time.sleep(1.0)
                v = person_view()
                if v:
                    break
        if v is None:
            stop_ev.set()
            done = "person lost before direction probe"
            print(done)
            return 0
        h_probe = v["h"]
        cmd["lin"] = 0.15
        time.sleep(1.5)
        cmd["lin"] = 0.0
        time.sleep(0.6)
        v = person_view()
        drive_sign = 1.0
        if v and v["h"] < h_probe - 3:
            drive_sign = -1.0
            print("probe: h %.0f -> %.0f, camera faces REAR, approach with lin=-%.2f"
                  % (h_probe, v["h"], LIN))
        elif v:
            print("probe: h %.0f -> %.0f, camera faces forward" % (h_probe, v["h"]))
        else:
            print("probe: person lost during probe - continue, sign +1")

        # --- rotate to centre ---
        done = "timeout"
        lost = 0
        hb = 0
        while time.time() - t0 < 30:
            v = person_view()
            if not v:
                lost += 1
                if lost > 3:
                    done = "lost in rotate"
                    break
                continue
            lost = 0
            bearing = (v["cx"] - CX) / CX
            if abs(bearing) < 0.08:
                print("centred (bearing %.2f), h=%.0f" % (bearing, v["h"]))
                break
            cmd["ang"] = sign * max(-0.4, min(0.4, ANG_GAIN * bearing))
            time.sleep(0.35)
            hb += 1
            if hb % 3 == 0:
                post("/api/lease/heartbeat", {})
        cmd["ang"] = 0.0

        # --- drive forward ---
        lost = 0
        bear_hist = []
        flips = 0
        while time.time() - t0 < args.max_s:
            v = person_view()
            if not v:
                lost += 1
                cmd["lin"] = 0.0
                if lost > 3:
                    done = "lost in drive"
                    break
                time.sleep(0.2)
                continue
            lost = 0
            if v["h"] >= 260:
                done = "hard stop (too close)"
                break
            if v["h"] >= args.h_target:
                done = "reached target size (%.0f px)" % v["h"]
                break
            bearing = (v["cx"] - CX) / CX
            bear_hist.append(bearing)
            if len(bear_hist) > 8:
                bear_hist.pop(0)
                if flips < 2 and all(abs(b) > 0.15 for b in bear_hist)                         and len(set(1 if b > 0 else -1 for b in bear_hist)) == 1:
                    sign = -sign
                    flips += 1
                    bear_hist = []
                    print("  bearing stuck, flip ang sign to %.0f" % sign)
            cmd["ang"] = sign * max(-0.25, min(0.25, ANG_GAIN * bearing))
            cmd["lin"] = drive_sign * LIN
            time.sleep(0.35)
            hb += 1
            if hb % 3 == 0:
                post("/api/lease/heartbeat", {})
                print("  ...h=%.0f bearing=%.2f t=%.0fs" % (v["h"], bearing, time.time() - t0))
        cmd["lin"] = 0.0
        cmd["ang"] = 0.0
        stop_ev.set()
        th.join(timeout=2)
        time.sleep(0.3)
        drive(0.0, 0.0)
        time.sleep(0.3)
    finally:
        drive(0.0, 0.0)
        post("/api/lease/release", {})
    v = person_view()
    print("DONE: %s; final view: %s" % (done, v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
