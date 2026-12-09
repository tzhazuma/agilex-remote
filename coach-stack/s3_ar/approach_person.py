#!/usr/bin/env python3
"""Approach the person using ONLY the calibrated left wrist camera
(the user's proposed pipeline: arm faces forward -> find person -> drive ->
then move the arm).

The wrist hand-eye chain gives the person's metric azimuth/distance in
base_link, so there is NO camera-direction ambiguity:
  1. detect + person_3d fit (knee/ankle floor rays + FK/hand-eye/K)
  2. ROTATE chassis by azimuth until |az| < 5 deg   (streaming thread, 10 Hz)
  3. DRIVE forward 0.15 m/s until distance <= 1.8 m
     guards: person lost x3 -> stop; dist < 1.0 -> overshoot stop;
             |az| > 15 deg -> re-rotate
  4. hand off: frame_servo (if framing bad) then rehearse report

Default --dry-run: prints azimuth/distance each cycle, no lease, no motion.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.environ.get("HARNESS_DIR", "/home/agilex/tpose_assist/kimi_harness")
KIN = os.path.join(HARNESS, "assets", "kinematics")
for p in (KIN, HARNESS):
    if p not in sys.path:
        sys.path.insert(0, p)

BASE = "http://127.0.0.1:8765"
CTRL = "kimi-approach"
SECRET = None
LIN = 0.15


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def person_metric():
    """Returns (azimuth_deg, distance_m, kps) or None."""
    import numpy as np
    import person_3d as P3D
    data = urllib.request.urlopen(BASE + "/frame?cam=2", timeout=30).read()
    if not data.startswith(b"\xff\xd8"):
        return None
    open("/tmp/approach.jpg", "wb").write(data)
    p = subprocess.run([os.path.join(HERE, "venv", "bin", "python"),
                        os.path.join(HERE, "pose_infer.py"), "/tmp/approach.jpg"],
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        return None
    people = json.loads(p.stdout.decode()).get("people", [])
    if not people:
        return None
    person = max(people, key=lambda x: x["score"])
    if float(person["score"]) < 0.4:
        return None
    box = person.get("box") or [0, 0, 0, 0]
    h_frac = (float(box[3]) - float(box[1])) / 480.0 if box else None
    st = get("/api/status")
    arm = [a for a in st["arms"] if a["side"] == "left"][0]
    q = np.radians(np.asarray(arm["joints_deg"], dtype=float))
    kin = person_metric.kin
    he = person_metric.he
    T = kin.fk(q) @ he
    fit = P3D.fit_person_3d(person["keypoints"], T, person_metric.K,
                            arm_base_height_m=1.05)
    pos = fit.get("position_base_m")
    if not pos or "floor" not in str(fit.get("position_source", "")):
        return ("nofit", None, None, h_frac)
    px, py = float(pos[0]), float(pos[1])
    # NOTE: dist is camera-to-person; the chassis centre sits ~0.2-0.3 m
    # behind the camera - the bbox-fraction stop criterion (PepperPose prior)
    # does not have this bias, which is why it is the primary criterion.
    return (math.degrees(math.atan2(py, px)), math.hypot(px, py),
            person["keypoints"], h_frac)


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--standoff", type=float, default=1.8)
    ap.add_argument("--max-s", type=float, default=90.0)
    args = ap.parse_args()

    import numpy as np
    from piper_kinematics import PiperKinematics
    person_metric.kin = PiperKinematics(os.path.join(KIN, "piper_description.urdf"))
    person_metric.he = np.asarray(json.loads(open(os.path.join(
        HARNESS, "assets", "handeye", "handeye_solution.json"),
        encoding="utf-8").read())["camera_to_link6"], dtype=float)
    person_metric.K = np.asarray(json.loads(open(os.path.join(
        HARNESS, "geometry.json"), encoding="utf-8").read())["cameras"]["2"]["K"],
        dtype=float)

    st = get("/api/status")
    gates = [("estop clear", not st["estop"]),
             ("lease free", not st["lease"]["held"]),
             ("chassis ok", st["chassis"].get("error_code",
                                             st["chassis"].get("error", 0)) == 0)]
    for name, ok in gates:
        print("gate %-12s %s" % (name + ":", "PASS" if ok else "FAIL"))
    if not all(ok for _, ok in gates):
        print("ABORT: gates failed")
        return 1

    cmd = {"lin": 0.0, "ang": 0.0}
    stop_ev = threading.Event()
    th = None

    def stream():
        while not stop_ev.is_set():
            try:
                post("/api/drive", cmd)
            except Exception:
                pass
            time.sleep(0.1)

    try:
        v = person_metric()
        if not v or v[0] == "nofit":
            print("no person in the wrist view - ask them to stand in front")
            return 1
        az0, d0, _, h0 = v
        print("person: azimuth %.1f deg, distance %.2f m, bbox_h_frac %s"
              % (az0, d0, ("%.2f" % h0) if h0 else "?"))

        if not args.execute:
            print("DRY-RUN: would rotate %.1f deg then drive to standoff. --execute to move."
                  % az0)
            return 0

        r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
        if not r.get("ok"):
            print("ABORT: lease:", r.get("error"))
            return 1
        SECRET = r["lease"]
        th = threading.Thread(target=stream, daemon=True)
        th.start()
        t0 = time.time()
        hb = 0
        phase = "rotate"
        lost = 0
        done = "timeout"
        az_hist = []
        frac_hist = []
        while time.time() - t0 < args.max_s:
            v = person_metric()
            hb += 1
            if hb % 3 == 0:
                post("/api/lease/heartbeat", {})
            if not v:
                lost += 1
                cmd["lin"] = 0.0
                cmd["ang"] = 0.0
                if lost > 3:
                    done = "person lost"
                    break
                time.sleep(0.2)
                continue
            if v[0] == "nofit":
                print("  fit unreliable - skip cycle")
                continue
            lost = 0
            az, dist, _, h_frac = v
            az_hist.append(az)
            if h_frac:
                frac_hist.append(h_frac)
                if len(frac_hist) > 3:
                    frac_hist.pop(0)
            if len(az_hist) > 3:
                az_hist.pop(0)
            az_s = sorted(az_hist)[len(az_hist) // 2]     # median smooth
            frac_s = sorted(frac_hist)[len(frac_hist) // 2] if frac_hist else None
            print("  [%s] az %.1f (sm %.1f)  dist %.2f  frac %s  t=%.0fs"
                  % (phase, az, az_s, dist,
                     ("%.2f" % frac_s) if frac_s else "?", time.time() - t0))
            # Primary stop in drive: bbox height fraction in the PepperPose
            # window (usable band 0.60-0.72). Metric dist is only the
            # overshoot guard - and it is camera-to-person, ~0.2-0.3 m
            # closer than the chassis centre, so it must not be the
            # primary criterion.
            if phase == "drive" and frac_s and 0.60 <= frac_s <= 0.72:
                done = "framed (bbox_h_frac %.2f)" % frac_s
                break
            if phase == "rotate":
                if abs(az_s) < 4.0:
                    cmd["ang"] = 0.0
                    phase = "drive"
                    continue
                cmd["ang"] = max(-0.25, min(0.25, 0.012 * az_s))
            else:
                if dist < 1.0:
                    done = "overshoot guard (%.2f m)" % dist
                    break
                if abs(az_s) > 8.0:
                    phase = "rotate"
                    cmd["lin"] = 0.0
                    continue
                cmd["lin"] = LIN
                cmd["ang"] = max(-0.1, min(0.1, 0.006 * az_s))
            time.sleep(0.2)
        cmd["lin"] = 0.0
        cmd["ang"] = 0.0
        print("DONE:", done)
    finally:
        stop_ev.set()
        if th:
            th.join(timeout=2)
        if SECRET:
            try:
                post("/api/drive", {"lin": 0.0, "ang": 0.0})
                post("/api/lease/release", {})
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
