#!/usr/bin/env python3
"""Replay saved live frames through rehearse.py with their original camera pose
(reconstructed from the report's joints_deg via FK + hand-eye). Regression test
for the framing gate."""
import json
import os
import subprocess
import sys

HERE = "/home/agilex/tpose_assist/pose_runtime"
HARNESS = "/home/agilex/tpose_assist/kimi_harness"
sys.path.insert(0, os.path.join(HARNESS, "assets", "kinematics"))
import numpy as np
from piper_kinematics import PiperKinematics

kin = PiperKinematics(os.path.join(HARNESS, "assets", "kinematics", "piper_description.urdf"))
he = json.loads(open(os.path.join(HARNESS, "assets", "handeye", "handeye_solution.json"),
                     encoding="utf-8").read())
T_link6_cam = np.asarray(he["camera_to_link6"], dtype=float)

for ts in sys.argv[1:]:
    rep_path = os.path.join(HERE, "runs", "rehearse_live_20261207_%s.json" % ts)
    frame = os.path.join(HERE, "runs", "frame_20261207_%s.jpg" % ts)
    rep = json.loads(open(rep_path, encoding="utf-8").read())
    joints = rep["live"]["joints_deg"]
    T = kin.fk(np.radians(np.asarray(joints, dtype=float))) @ T_link6_cam
    gt = {"T_base_link_cam": T.tolist()}
    gt_path = "/tmp/replay_gt_%s.json" % ts
    open(gt_path, "w").write(json.dumps(gt))
    p = subprocess.run(
        [os.path.join(HERE, "venv", "bin", "python"), os.path.join(HERE, "rehearse.py"),
         "--image", frame, "--groundtruth", gt_path, "--arm", "left"],
        capture_output=True, timeout=300)
    if p.returncode != 0:
        print(ts, "FAILED:", p.stderr.decode()[-200:])
        continue
    r = json.loads(p.stdout.decode())
    print("=== %s: framing=%s missing=%s reliable=%s" % (
        ts, r.get("framing", {}).get("ok"), r.get("framing", {}).get("missing"),
        r.get("posture", {}).get("reliable")))
    print("    verdict:", r.get("verdict"))
