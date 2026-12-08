#!/usr/bin/env python3
"""Execute a real pointing gesture at a person's flagged joint.

Pipeline (all gates must pass before any motion):
  1. fresh detection: person must be visible NOW with good framing
  2. fresh metric position (knee/ankle floor rays) - stale positions refused
  3. choose the target joint from the actionable metrics (or --joint)
  4. PG.solve_point -> pointing pose + gate (recomputed on the FRESH position)
  5. bubble check along the interpolated path (link6 xy vs person >= 0.60 m)
  6. traj: current -> point pose (<=8 deg steps), hold, back to start

Default --dry-run prints the plan and sends nothing.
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
CTRL = "kimi-point"
SECRET = None
BUBBLE_M = 0.60
MAX_STEP = 8.0
DT = 0.3
HOLD_S = 2.0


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


def play_and_wait(steps, side, tol=4.0, timeout_s=90):
    post("/api/traj/load", {"side": side, "name": "point", "points": steps, "dt": DT})
    r = post("/api/traj/play", {"side": side, "speed": 1.0})
    if not r.get("ok"):
        return False, "play failed: %s" % r.get("error")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(0.8)
        st = get("/api/status")
        arm = [a for a in st["arms"] if a["side"] == side][0]
        err = max(abs(a - b) for a, b in zip(arm["joints_deg"], steps[-1]))
        if err < tol:
            return True, "reached (err %.2f)" % err
    return False, "timeout"


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--arm", default="left")
    ap.add_argument("--joint", default=None, help="e.g. left_shoulder (default: first actionable)")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    import numpy as np
    import person_geometry as PG
    from piper_kinematics import PiperKinematics

    kin = PiperKinematics(os.path.join(KIN, "piper_description.urdf"))
    g = PG.ArmGeometry(args.arm)

    st = get("/api/status")
    gates = [("estop clear", not st["estop"]),
             ("lease free", not st["lease"]["held"])]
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
    if not rep.get("framing", {}).get("ok"):
        print("ABORT: framing insufficient:", rep.get("framing", {}).get("missing"))
        return 1
    p3 = rep.get("person_3d") or {}
    pos = p3.get("position_base_m")
    if not pos or "floor" not in str(p3.get("position_source", "")):
        print("ABORT: no reliable floor position")
        return 1
    px, py = float(pos[0]), float(pos[1])
    center = [px, py, -1.05 + 0.95]
    joints3d = p3.get("joints_3d") or {}

    pick = args.joint
    if pick is None:
        targets = rep.get("target_joints") or []
        pick = next((j for j in targets if j in joints3d), None)
    if pick is None or pick not in joints3d:
        print("ABORT: no actionable target joint (pick=%s)" % pick)
        return 1
    tgt = joints3d[pick]
    print("person at (%.2f, %.2f); pointing at %s (%.2f, %.2f, %.2f)"
          % (px, py, pick, tgt[0], tgt[1], tgt[2]))

    sol = PG.solve_point(g, tgt, center)
    print("pointing feasible:", sol.get("feasible"),
          "err %.2f deg" % float(sol.get("pointing_error_deg", -1)),
          "clear %.2f m" % float(sol.get("fingertip_clearance_m", -1)))
    gate = sol.get("gate") or {}
    print("gate:", {k: gate.get(k) for k in ("outside_bubble", "clearance_ok",
                                             "within_reach", "pointing_ok", "pass")})
    if not sol.get("feasible") or not gate.get("pass"):
        print("ABORT: pointing gate failed")
        return 1

    target = [float(x) for x in sol["joints_deg"]]
    cur = [float(x) for x in arm_st["joints_deg"]]
    max_delta = max(abs(t - c) for c, t in zip(cur, target))
    n = max(2, int(-(-max_delta // MAX_STEP)) + 1)
    steps = [[round(c + (t - c) * i / n, 2) for c, t in zip(cur, target)]
             for i in range(1, n + 1)]
    back = [[round(c + (t - c) * i / 3.0, 2) for c, t in zip(target, cur)]
            for i in (1, 2, 3)]

    min_d = 1e9
    for q in [cur] + steps:
        T = kin.fk(np.radians(np.asarray(q, dtype=float)))
        d = math.hypot(T[0, 3] - px, T[1, 3] - py)
        min_d = min(min_d, d)
    print("min link6->person along path: %.2f m (bubble %.2f)" % (min_d, BUBBLE_M))
    if min_d < BUBBLE_M:
        print("ABORT: path enters the person bubble")
        return 1

    print("plan: %d waypoints out, hold %.0fs, 3 waypoints back" % (len(steps), HOLD_S))
    if not args.execute:
        print("DRY-RUN: no motion sent. Re-run with --execute.")
        return 0

    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("ok"):
        print("ABORT: lease:", r.get("error"))
        return 1
    SECRET = r["lease"]
    try:
        ok, msg = play_and_wait(steps, args.arm)
        print("out:", ok, msg)
        if not ok:
            return 1
        post("/api/lease/heartbeat", {})
        time.sleep(HOLD_S)
        ok, msg = play_and_wait(back, args.arm)
        print("back:", ok, msg)
    finally:
        post("/api/lease/release", {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
