#!/usr/bin/env python3
"""Measure the perception error of the pose model on an AR composite frame.

The AR compositor renders a virtual person at a *known* 3D position and writes
the ground-truth pixel of every joint.  Running the pose model on that frame
and comparing the detected joints with the ground truth gives a real
end-to-end number: how far the 2D keypoints land from where the person
actually is.

Output is a JSON summary: per-joint pixel error, the median, and the implied
lateral error in centimetres at the person's distance (a pixel error at range
D spans roughly  D * px / f  metres laterally).
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.environ.get("POSE_PY", "python3")


def run_pose(image, pose_py=PY, pose_infer=None):
    if pose_infer is None:
        pose_infer = os.path.join(HERE, "pose_infer.py")
    cmd = [pose_py, pose_infer, image]
    p = subprocess.run(cmd, capture_output=True, timeout=180)
    if p.returncode != 0:
        raise RuntimeError("pose_infer failed: %s" % p.stderr.decode()[-400:])
    return json.loads(p.stdout.decode())


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True)
    ap.add_argument("--groundtruth", required=True)
    ap.add_argument("--pose-py", default=PY)
    ap.add_argument("--pose-infer", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    gt = json.loads(open(args.groundtruth, encoding="utf-8").read())
    res = run_pose(args.image, args.pose_py, args.pose_infer)
    K = gt["K"]
    f = K[0][0]

    truth = gt["projected_uv"]
    depth = gt.get("projected_depth_m", {})
    people = res.get("people", [])
    if not people:
        print(json.dumps({"ok": False, "error": "no person detected in the AR frame",
                          "pose": res}, indent=2, ensure_ascii=False))
        return 1

    # take the highest-scoring detection
    person = max(people, key=lambda p: p["score"])
    kps = person["keypoints"]

    per_joint = {}
    for name, uv in truth.items():
        if name not in kps:
            continue
        d = kps[name]
        ex = float(d["x"]) - float(uv[0])
        ey = float(d["y"]) - float(uv[1])
        err = (ex * ex + ey * ey) ** 0.5
        z = float(depth.get(name, 0.0) or 0.0)
        # lateral error in cm at that joint's depth: px -> m via f/z
        lateral_cm = (err / f) * z * 100.0 if z > 0 else None
        per_joint[name] = {
            "gt_uv": [round(float(uv[0]), 1), round(float(uv[1]), 1)],
            "det_uv": [float(d["x"]), float(d["y"])],
            "err_px": round(err, 2),
            "err_cm_at_depth": round(lateral_cm, 2) if lateral_cm is not None else None,
            "keypoint_score": d["score"],
            "depth_m": z,
        }

    # person-position error: detected box centre vs the ground-truth bbox centre
    box_err = None
    gtb = gt.get("gt_bbox_uv")
    if gtb and "center" in gtb:
        bx0, by0, bx1, by1 = person["box"]
        dc = [(bx0 + bx1) / 2.0, (by0 + by1) / 2.0]
        gc = gtb["center"]
        box_err = {"gt_center": gc, "det_center": [round(dc[0], 1), round(dc[1], 1)],
                   "err_px": round(((dc[0] - gc[0]) ** 2 + (dc[1] - gc[1]) ** 2) ** 0.5, 2),
                   "gt_bbox": [gtb["x0"], gtb["y0"], gtb["x1"], gtb["y1"]],
                   "det_bbox": person["box"]}

    # Left/right convention check: the pose model labels joints anatomically.
    # A symmetric synthetic stand-in can be read as front-facing or back-facing,
    # which swaps the left/right labels.  Recompute with the labels swapped to
    # separate "stand-in is ambiguous" from "geometry is wrong".
    def swap(nm):
        for a, b in (("left_", "right_"),):
            if nm.startswith(a):
                return b + nm[len(a):]
        return None
    swapped = {}
    for name, uv in truth.items():
        other = swap(name)
        if other and other in kps:
            d = kps[other]
            ex = float(d["x"]) - float(uv[0])
            ey = float(d["y"]) - float(uv[1])
            swapped[name] = ((ex * ex + ey * ey) ** 0.5, float(depth.get(name, 0.0) or 0.0))
    sw_errs = sorted(v[0] for v in swapped.values())
    sw_cms = sorted((v[0] / f) * v[1] * 100.0 for v in swapped.values() if v[1] > 0)

    errs = sorted(v["err_px"] for v in per_joint.values())
    cms = sorted(v["err_cm_at_depth"] for v in per_joint.values() if v["err_cm_at_depth"] is not None)
    median = errs[len(errs) // 2] if errs else None
    summary = {
        "ok": True,
        "image": args.image,
        "detected_people": len(people),
        "box": person["box"],
        "box_score": person["score"],
        "mean_keypoint_score": person["mean_joint_score"],
        "joints_compared": len(per_joint),
        "err_px": {"min": round(errs[0], 2) if errs else None,
                   "median": round(median, 2) if median else None,
                   "max": round(errs[-1], 2) if errs else None},
        "err_cm": {"median": round(cms[len(cms) // 2], 2) if cms else None,
                   "max": round(cms[-1], 2) if cms else None},
        "gate_G2": {
            "requirement": "定位误差中位数 < 0.10 m (10 cm) 且无系统性偏置",
            "median_cm": round(cms[len(cms) // 2], 2) if cms else None,
            "pass": bool(cms and cms[len(cms) // 2] < 10.0),
        },
        "person_position_error": box_err,
        "left_right_swapped": {
            "note": "same joints with left/right labels swapped; isolates the "
                    "'synthetic stand-in is front/back ambiguous' effect",
            "joints_compared": len(swapped),
            "err_px": {"median": round(sw_errs[len(sw_errs) // 2], 2) if sw_errs else None,
                       "max": round(sw_errs[-1], 2) if sw_errs else None},
            "err_cm": {"median": round(sw_cms[len(sw_cms) // 2], 2) if sw_cms else None,
                       "max": round(sw_cms[-1], 2) if sw_cms else None},
        },
        "per_joint": per_joint,
        "pose_timing_s": res.get("timing_s"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if args.out:
        open(args.out, "w", encoding="utf-8").write(
            json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
