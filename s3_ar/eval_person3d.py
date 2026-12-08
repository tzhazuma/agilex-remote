#!/usr/bin/env python3
"""Validate the monocular 3D fit on an AR composite (ground truth known).

The AR compositor places a virtual person at an exact 3D position on the
floor and writes that position into the ground-truth json.  This script runs
the pose model on the same frame, fits the person with `fit_person_3d`, and
reports the error against the truth.

Run it on the robot (it needs the pose backend):
    ./venv/bin/python eval_person3d.py --image left_stand_ar.jpg \
        --groundtruth left_stand_groundtruth.json \
        --pose-py ./venv/bin/python --pose-infer pose_infer.py
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def run_pose(image, pose_py, pose_infer):
    p = subprocess.run([pose_py, pose_infer, image], capture_output=True, timeout=180)
    if p.returncode != 0:
        raise RuntimeError("pose_infer failed: %s" % p.stderr.decode()[-300:])
    return json.loads(p.stdout.decode())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True)
    ap.add_argument("--groundtruth", required=True)
    ap.add_argument("--pose-py", default="python3")
    ap.add_argument("--pose-infer", default=os.path.join(HERE, "pose_infer.py"))
    ap.add_argument("--person3d", default=None,
                    help="path to person_3d.py (defaults to the harness copy)")
    ap.add_argument("--arm-base-height", type=float, default=1.05)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    here = HERE
    if args.person3d is None:
        for cand in ("/home/agilex/tpose_assist/kimi_harness/person_3d.py",):
            if os.path.exists(cand):
                args.person3d = cand
                break
    if args.person3d is None or not os.path.exists(args.person3d):
        print(json.dumps({"ok": False, "error": "person_3d.py not found"}))
        return 1
    sys.path.insert(0, os.path.dirname(args.person3d))
    import person_3d

    gt = json.loads(open(args.groundtruth, encoding="utf-8").read())
    res = run_pose(args.image, args.pose_py, args.pose_infer)
    people = res.get("people", [])
    if not people:
        print(json.dumps({"ok": False, "error": "no person detected"}))
        return 1
    person = max(people, key=lambda p: p["score"])

    import numpy as np
    T = np.asarray(gt["T_base_link_cam"], dtype=float)
    K = np.asarray(gt["K"], dtype=float)
    fit = person_3d.fit_person_3d(person["keypoints"], T, K,
                                  arm_base_height_m=args.arm_base_height)

    truth = gt.get("human_joints_base") or gt.get("joints_base") or {}
    out = {"ok": True, "image": args.image, "fit": fit,
           "reproj_rms_px": fit.get("reproj_rms_px"),
           "fit_quality": fit.get("fit_quality")}
    if "left_ankle" in truth and "right_ankle" in truth:
        a = np.asarray(truth["left_ankle"], dtype=float)
        b = np.asarray(truth["right_ankle"], dtype=float)
        gt_xy = (a + b) / 2.0
        est = np.asarray(fit.get("position_base_m", [np.nan, np.nan]), dtype=float)
        err = float(np.linalg.norm(est - gt_xy[:2]))
        out["ground_truth_floor_xy_m"] = [round(float(gt_xy[0]), 4), round(float(gt_xy[1]), 4)]
        out["estimated_floor_xy_m"] = [round(float(est[0]), 4), round(float(est[1]), 4)]
        out["position_error_m"] = round(err, 4)
        out["position_error_cm"] = round(err * 100.0, 2)
        if "head" in truth:
            out["gt_height_m"] = round(float(truth["head"][2]) + args.arm_base_height, 4)
    if "projected_uv" in gt:
        out["gt_bbox_uv"] = gt.get("gt_bbox_uv")
    print(json.dumps(out, indent=2, ensure_ascii=False))
    if args.out:
        open(args.out, "w", encoding="utf-8").write(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
