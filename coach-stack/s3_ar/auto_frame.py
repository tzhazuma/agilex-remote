#!/usr/bin/env python3
"""Active framing: person is there but badly framed (head/shoulders out) ->
move the left arm to a survey pose aimed at the person's ACTUAL ground
position, then re-run the rehearsal.

Default is --dry-run: prints the full plan, sends nothing.
With --execute: lease -> 5-waypoint joint trajectory -> verify -> re-rehearse.

Safety gates (ALL must pass before any motion):
  estop clear, lease free, arm has no fault, person visible with reliable
  floor position (knee/ankle rays), FK-checked min distance along the whole
  path >= 0.60 m from the person centre in base_link xy.
"""
import argparse
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.environ.get("HARNESS_DIR", "/home/agilex/tpose_assist/kimi_harness")
KIN = os.path.join(HARNESS, "assets", "kinematics")
for p in (KIN, HARNESS):
    if p not in sys.path:
        sys.path.insert(0, p)

BASE = "http://127.0.0.1:8765"
CTRL = "kimi-autoframe"
SECRET = None
BUBBLE_M = 0.60
WAYPOINTS = 5
MOVE_S = 4.0


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def rehearse(arm):
    p = subprocess.run(
        [os.path.join(HERE, "venv", "bin", "python"),
         os.path.join(HERE, "rehearse.py"), "--live", "--arm", arm],
        capture_output=True, timeout=300)
    if p.returncode != 0:
        return None, "rehearse exited %d: %s" % (p.returncode, p.stderr.decode()[-200:])
    return json.loads(p.stdout.decode()), None


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--arm", default="left")
    ap.add_argument("--execute", action="store_true",
                    help="actually move (default: dry-run, no motion)")
    args = ap.parse_args()

    import numpy as np
    import person_geometry as PG
    from piper_kinematics import PiperKinematics

    kin = PiperKinematics(os.path.join(KIN, "piper_description.urdf"))
    g = PG.ArmGeometry(args.arm)

    st = get("/api/status")
    gates = []
    gates.append(("estop clear", not st["estop"]))
    gates.append(("lease free", not st["lease"]["held"]))
    arm_st = [a for a in st["arms"] if a["side"] == args.arm][0]
    gates.append(("no fault", all(not f for f in (arm_st.get("faults") or []))
                  and arm_st.get("feedback_fault") is False))
    for name, ok in gates:
        print("gate %-12s %s" % (name + ":", "PASS" if ok else "FAIL"))
    if not all(ok for _, ok in gates):
        print("ABORT: gates failed")
        return 1

    rep, err = rehearse(args.arm)
    if err:
        print("ABORT:", err)
        return 1
    if rep.get("framing", {}).get("ok"):
        print("already framed - nothing to do. verdict:", rep.get("verdict"))
        return 0
    if not rep.get("pose", {}).get("count"):
        print("no person visible - nothing to do")
        return 0
    p3 = rep.get("person_3d") or {}
    pos = p3.get("position_base_m")
    if not pos or "floor" not in str(p3.get("position_source", "")):
        print("ABORT: no reliable floor position (source=%s)" % p3.get("position_source"))
        return 1
    px, py = float(pos[0]), float(pos[1])
    dist = min(1.9, max(1.2, math.hypot(px, py)))
    az = math.degrees(math.atan2(py, px))
    print("person at base_link (%.2f, %.2f) -> survey dist %.2f az %.1f deg"
          % (px, py, dist, az))

    survey = None
    for d in (dist, 1.45, 1.7, 1.9):
        s = PG.solve_survey(g, d, az)
        if s.get("feasible"):
            survey = s
            break
    if survey is None:
        print("ABORT: no feasible survey pose")
        return 1
    target = [float(x) for x in survey["joints_deg"]]
    cur = [float(x) for x in arm_st["joints_deg"]]
    print("survey joints:", [round(x, 2) for x in target])

    steps = []
    max_delta = max(abs(t - c) for c, t in zip(cur, target))
    n = max(WAYPOINTS, int(-(-max_delta // 8.0)) + 1)   # <=8 deg per waypoint:
    for i in range(1, n + 1):                           # the server clamps any
        f = i / float(n)                                # target >15 deg from the
        steps.append([round(c + (t - c) * f, 2)          # measured angle, so big
                      for c, t in zip(cur, target)])    # swings must be split
    dt = 0.3

    # bubble check along the whole path (FK, link6 xy vs person centre)
    min_d = 1e9
    for q in [cur] + steps:
        T = kin.fk(np.radians(np.asarray(q, dtype=float)))
        d = math.hypot(T[0, 3] - px, T[1, 3] - py)
        min_d = min(min_d, d)
    print("min link6->person distance along path: %.2f m (bubble %.2f)" % (min_d, BUBBLE_M))
    if min_d < BUBBLE_M:
        print("ABORT: path enters the person bubble")
        return 1

    dt = MOVE_S / float(WAYPOINTS)
    print("trajectory: %d waypoints, dt=%.2fs, total %.1fs" % (len(steps), dt, MOVE_S))
    if not args.execute:
        print("DRY-RUN: plan ready, no motion sent. Re-run with --execute.")
        return 0

    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("ok"):
        print("ABORT: lease:", r.get("error"))
        return 1
    SECRET = r["lease"]
    try:
        r = post("/api/traj/load", {"side": args.arm, "name": "autoframe",
                                    "points": steps, "dt": dt})
        print("traj load:", r.get("ok"), r.get("error"))
        if not r.get("ok"):
            return 1
        post("/api/lease/heartbeat", {})
        r = post("/api/traj/play", {"side": args.arm, "speed": 1.0})
        print("traj play:", r.get("ok"), r.get("error"))
        err = 999.0
        deadline = time.time() + 60
        while time.time() < deadline:
            time.sleep(1.0)
            st2 = get("/api/status")
            arm2 = [a for a in st2["arms"] if a["side"] == args.arm][0]
            err = max(abs(a - b) for a, b in zip(arm2["joints_deg"], target))
            if err < 4.0:
                break
        print("reached, max joint err %.2f deg" % err)
        rep2, err = rehearse(args.arm)
        if err:
            print("re-rehearse failed:", err)
            return 1
        print("final framing ok:", rep2.get("framing", {}).get("ok"))
        print("final verdict:", rep2.get("verdict"))
        out = os.path.join(HERE, "runs", "autoframe_result.json")
        open(out, "w").write(json.dumps(rep2, indent=2, ensure_ascii=False))
        print("saved:", out)
    finally:
        post("/api/lease/release", {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
