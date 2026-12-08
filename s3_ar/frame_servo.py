#!/usr/bin/env python3
"""Visual-servo framing: centre the person in the wrist camera by nudging
arm joints, using the REAL image (numeric image Jacobian from FK+hand-eye+K).
Much more robust than the analytic survey pose, which put the person at
pixel (371,-40) - outside the frame - on its only live attempt.

Needs the person's hips or knees visible already (any reasonable view).
Target: hip midpoint at the image centre; 4 iterations max, <=6 deg per
iteration, bubble-checked against the person's floor-constrained position.

Default --dry-run: analysis only, no motion.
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
CTRL = "kimi-frame-servo"
SECRET = None
BUBBLE_M = 0.60
TARGET_PX = (320.0, 300.0)   # slightly below centre leaves headroom for the head
MAX_ITERS = 4
STEP_DEG = 6.0


def post(path, body, timeout=15):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())


def get(path, timeout=10):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def grab(path):
    data = urllib.request.urlopen(BASE + "/frame?cam=2", timeout=30).read()
    if not data.startswith(b"\xff\xd8"):
        return False
    open(path, "wb").write(data)
    return True


def detect(image):
    p = subprocess.run([os.path.join(HERE, "venv", "bin", "python"),
                        os.path.join(HERE, "pose_infer.py"), image],
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        return []
    return json.loads(p.stdout.decode()).get("people", [])


def hip_mid(kps):
    cands = [kps.get(n) for n in ("left_hip", "right_hip")]
    cands = [c for c in cands if c and float(c.get("score", 0)) >= 0.3]
    if cands:
        return (sum(float(c["x"]) for c in cands) / len(cands),
                sum(float(c["y"]) for c in cands) / len(cands))
    return None


def framing(kps):
    groups = {"head": ["nose"], "shoulders": ["left_shoulder", "right_shoulder"],
              "hips": ["left_hip", "right_hip"], "ankles": ["left_ankle", "right_ankle"]}
    missing = [g for g, names in groups.items()
               if not all(float((kps.get(n) or {}).get("score", 0)) >= 0.3 for n in names)]
    return (not any(g in ("head", "shoulders", "hips") for g in missing)), missing


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--arm", default="left")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    import numpy as np
    import person_3d as P3D
    from piper_kinematics import PiperKinematics

    kin = PiperKinematics(os.path.join(KIN, "piper_description.urdf"))
    he = json.loads(open(os.path.join(HARNESS, "assets", "handeye",
                                      "handeye_solution.json"),
                         encoding="utf-8").read())
    T_l6c = np.asarray(he["camera_to_link6"], dtype=float)
    geo = json.loads(open(os.path.join(HARNESS, "geometry.json"),
                          encoding="utf-8").read())
    K = np.asarray(geo["cameras"]["2"]["K"], dtype=float)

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

    tmp = "/tmp/servo.jpg"
    if not grab(tmp):
        print("ABORT: no frame")
        return 1
    people = detect(tmp)
    person = max(people, key=lambda p: p["score"]) if people else None
    if person is None:
        print("no person visible - nothing to do")
        return 0
    kps = person["keypoints"]

    def cam_T(joints):
        return kin.fk(np.radians(np.asarray(joints, dtype=float))) @ T_l6c

    def project(T_blc, xyz):
        p = np.linalg.inv(T_blc) @ np.array([xyz[0], xyz[1], xyz[2], 1.0])
        u = K @ p[:3]
        return np.array([u[0] / u[2], u[1] / u[2]])

    moved = False
    for it in range(MAX_ITERS):
        hm = hip_mid(kps)
        ok, missing = framing(kps)
        if ok:
            print("framing OK after %d iteration(s)" % it)
            break
        if hm is None:
            print("ABORT: hips not visible - cannot servo (missing %s)" % missing)
            return 1
        st = get("/api/status")
        q = [float(x) for x in [a for a in st["arms"]
                                if a["side"] == args.arm][0]["joints_deg"]]
        T0 = cam_T(q)
        fit = P3D.fit_person_3d(kps, T0, K, arm_base_height_m=1.05)
        pos = fit.get("position_base_m")
        if not pos or "floor" not in str(fit.get("position_source", "")):
            print("ABORT: no reliable floor position")
            return 1
        px, py = float(pos[0]), float(pos[1])
        # person's body centre at hip height (~0.95 m above floor)
        body = (px, py, -1.05 + 0.95)
        uv0 = project(T0, body)
        err = np.array(TARGET_PX) - uv0
        print("iter %d: hip_mid=(%.0f,%.0f) err=(%.0f,%.0f) person=(%.2f,%.2f)"
              % (it, uv0[0], uv0[1], err[0], err[1], px, py))
        if abs(err[0]) < 25 and abs(err[1]) < 25:
            print("centred; remaining missing groups: %s" % missing)
            break

        J = np.zeros((2, 4))
        for j in range(4):
            qj = list(q)
            qj[j] += 2.0
            J[:, j] = (project(cam_T(qj), body) - uv0) / 2.0
        dq, *_ = np.linalg.lstsq(J, err, rcond=None)
        dq = np.clip(dq, -STEP_DEG, STEP_DEG)
        if np.max(np.abs(dq)) < 0.3:
            print("no effective direction; stop")
            break
        q_new = [round(q[j] + (dq[j] if j < 4 else 0.0), 2) for j in range(6)]
        Tn = cam_T(q_new)
        d = math.hypot(Tn[0, 3] - px, Tn[1, 3] - py)
        print("  move dq:", [round(float(x), 2) for x in dq],
              "-> link6-person dist %.2f m" % d)
        if d < BUBBLE_M:
            print("ABORT: move enters the person bubble")
            return 1
        if not args.execute:
            print("DRY-RUN: would move to", q_new)
            return 0
        if not moved:
            r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
            if not r.get("ok"):
                print("ABORT: lease:", r.get("error"))
                return 1
            SECRET = r["lease"]
            moved = True
        r = post("/api/arm/target", {"side": args.arm, "joints_deg": q_new})
        print("  target set:", r.get("ok"))
        post("/api/lease/heartbeat", {})
        time.sleep(1.6)
        if not grab(tmp):
            break
        people = detect(tmp)
        person = max(people, key=lambda p: p["score"]) if people else None
        if person is None:
            print("person lost during servo")
            break
        kps = person["keypoints"]

    if moved:
        post("/api/lease/release", {})
    p = subprocess.run([os.path.join(HERE, "venv", "bin", "python"),
                        os.path.join(HERE, "rehearse.py"), "--live",
                        "--arm", args.arm], capture_output=True, timeout=300)
    if p.returncode == 0:
        rep = json.loads(p.stdout.decode())
        print("final framing:", rep.get("framing", {}).get("ok"),
              "| verdict:", rep.get("verdict"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
