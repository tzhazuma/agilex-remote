#!/usr/bin/env python3
"""离线演练：把整条链路跑一遍，输出「机器人会怎么做」。

这是「先在空气中尝试」的那个演练：全程只读，**不动机器人**。

    survey_plan   -> 手臂摆到能看见人的位姿
    person_pose   -> 2D 关键点
    posture_eval  -> 哪些关节做错了（只取左右不对称这类与视角无关的指标）
    person_3d     -> 人的地面位置 + 每个关节的米制 3D 坐标
    point_target  -> 指那个关节的位姿 + 安全门
    shadow_plan   -> guard->point->hold->return 四段影子轨迹

用法（机器人上）：
    ./venv/bin/python rehearse.py --image /path/frame.jpg \
        --groundtruth /path/frame_groundtruth.json \
        --pose-py ./venv/bin/python --pose-infer pose_infer.py --arm left
"""
import argparse
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.environ.get("HARNESS_DIR", "/home/agilex/tpose_assist/kimi_harness")
for p in (HERE, HARNESS):
    if p and os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)


def run_pose(image, pose_py, pose_infer):
    p = subprocess.run([pose_py, pose_infer, image], capture_output=True, timeout=180)
    if p.returncode != 0:
        raise RuntimeError("pose_infer failed: %s" % p.stderr.decode()[-300:])
    return json.loads(p.stdout.decode())


def joints_3d_ray_plane(kps, T, K, center_xy, min_score=0.2):
    """Back-project each keypoint onto the vertical plane through the person's
    fitted ground position (normal = horizontal camera->person direction).

    Monocular, no depth: consistent with person_3d's ground fix and good
    enough to aim a pointing gesture at a joint.
    """
    import numpy as np
    cam = T[:3, 3]
    n = np.array([cam[0] - center_xy[0], cam[1] - center_xy[1], 0.0])
    n = n / (np.linalg.norm(n) + 1e-9)
    c0 = np.array([center_xy[0], center_xy[1], cam[2]])
    Kinv = np.linalg.inv(K)
    R = T[:3, :3]
    out = {}
    for name, v in (kps or {}).items():
        if not isinstance(v, dict) or "x" not in v:
            continue
        if float(v.get("score", 1.0)) < min_score:
            continue
        ray_b = R @ (Kinv @ np.array([v["x"], v["y"], 1.0]))
        denom = float(n @ ray_b)
        if abs(denom) < 1e-6:
            continue
        s = float(n @ (c0 - cam)) / denom
        if s <= 0:
            continue
        p = cam + s * ray_b
        out[name] = [round(float(p[0]), 4), round(float(p[1]), 4),
                     round(float(p[2]), 4)]
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", default=None)
    ap.add_argument("--groundtruth", default=None,
                    help="AR 合成帧的 *_groundtruth.json（提供相机位姿）")
    ap.add_argument("--pose-py", default=os.path.join(HERE, "venv", "bin", "python"))
    ap.add_argument("--pose-infer", default=os.path.join(HERE, "pose_infer.py"))
    ap.add_argument("--arm", default="left")
    ap.add_argument("--live", action="store_true",
                    help="grab a live frame (/frame) and compute the camera pose "
                         "from /state joints + FK + hand-eye, instead of an AR "
                         "ground truth json")
    ap.add_argument("--state-url", default="http://127.0.0.1:8790/state")
    ap.add_argument("--frame-url", default="http://127.0.0.1:8765/frame")
    ap.add_argument("--survey-distance", type=float, default=1.70)
    ap.add_argument("--survey-azimuth", type=float, default=0.0)
    ap.add_argument("--arm-base-height", type=float, default=1.05)
    ap.add_argument("--out", default=None)
    ap.add_argument("--trace-out", default=None,
                    help="optional trace/1 JSONL path (stage-attributed events)")
    args = ap.parse_args()

    import numpy as np
    import person_geometry as PG
    import person_3d as P3D
    import posture_rules as PR
    import skills_person as SP

    gt = {}
    live_info = None
    if args.live:
        import urllib.request
        state = json.loads(urllib.request.urlopen(args.state_url, timeout=10).read().decode())
        arm_state = ((state.get("state") or {}).get("arms") or {}).get(args.arm) or {}
        joints = arm_state.get("joints_deg")
        if not joints:
            print(json.dumps({"ok": False, "error": "no joints for arm %s in /state" % args.arm}))
            return 1
        kin_dir = os.path.join(HARNESS, "assets", "kinematics")
        if kin_dir not in sys.path:
            sys.path.insert(0, kin_dir)
        from piper_kinematics import PiperKinematics
        kin = PiperKinematics(os.path.join(kin_dir, "piper_description.urdf"))
        he_name = "handeye_solution.json" if args.arm == "left" else "right_handeye_solution.json"
        he = json.loads(open(os.path.join(HARNESS, "assets", "handeye", he_name),
                             encoding="utf-8").read())
        T_live = kin.fk(np.radians(np.asarray(joints, dtype=float))) \
            @ np.asarray(he["camera_to_link6"], dtype=float)
        cam_id = 2 if args.arm == "left" else 0
        img_path = "/tmp/rehearse_live_%s.jpg" % args.arm
        data = urllib.request.urlopen("%s?cam=%d" % (args.frame_url, cam_id),
                                      timeout=40).read()
        if not data.startswith(b"\xff\xd8"):
            print(json.dumps({"ok": False, "error": "no jpeg from /frame cam=%d" % cam_id}))
            return 1
        open(img_path, "wb").write(data)
        args.image = img_path
        gt = {"T_base_link_cam": T_live.tolist(),
              "image_roll_deg": PG.roll_from_cam_pose(T_live)}
        live_info = {"joints_deg": joints, "frame": img_path,
                     "he_control_ready": he.get("control_ready"),
                     "he_loo_mm_mean": he.get("loo_position_error_mm_mean")}
    else:
        if not args.image:
            print(json.dumps({"ok": False, "error": "--image required unless --live"}))
            return 1
        gt_path = args.groundtruth or (args.image.replace(".jpg", "_groundtruth.json"))
        if os.path.exists(gt_path):
            gt = json.loads(open(gt_path, encoding="utf-8").read())
    if "T_base_link_cam" not in gt:
        print(json.dumps({"ok": False, "error": "no camera pose available (need a "
                              "ground truth json with T_base_link_cam)"}))
        return 1
    T = np.asarray(gt["T_base_link_cam"], dtype=float)
    geo = json.loads(open(os.path.join(HARNESS, "geometry.json"), encoding="utf-8").read())
    cam_key = "0" if args.arm == "right" else "2"
    K = np.asarray(geo["cameras"][cam_key]["K"], dtype=float)

    trace = None
    if args.trace_out:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import trace as trace_mod
        trace = trace_mod.Trace(args.trace_out,
                                task="human_coach_rehearse")

    report = {"ok": True, "image": args.image, "arm": args.arm}
    if live_info:
        report["live"] = live_info

    # --- 1. 侦测位姿 ---------------------------------------------------
    g = PG.ArmGeometry(args.arm)
    survey = PG.solve_survey(g, args.survey_distance, args.survey_azimuth)
    report["survey"] = {"feasible": survey["feasible"],
                         "joints_deg": survey["joints_deg"],
                         "camera_height_m": survey["camera_height_m"],
                         "camera_to_human_m": survey["camera_to_human_m"],
                         "pointing_axis_error_deg": survey["pointing_axis_error_deg"]}

    # --- 2. 2D 关键点 ---------------------------------------------------
    pose = run_pose(args.image, args.pose_py, args.pose_infer)
    people = pose.get("people", [])
    report["pose"] = {"count": len(people), "timing_s": pose.get("timing_s")}
    if not people:
        report["verdict"] = "no person detected - nothing to point at"
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    person = max(people, key=lambda p: p["score"])
    if trace:
        trace.person_detected(track_id="t0", bbox=person.get("box"),
                              conf=round(float(person["score"]), 3),
                              src=args.image)
    kps = person["keypoints"]
    report["pose"].update({"box": person["box"], "score": person["score"],
                           "mean_keypoint_score": person["mean_joint_score"]})

    # --- 2b. 取景完整性门：头/肩/髋不在画面里时，指标和指向都不可信 -------
    try:
        import cv2 as _cv2
        _img = _cv2.imread(args.image)
        ih, iw = (_img.shape[:2] if _img is not None else (480, 640))
    except Exception:
        ih, iw = 480, 640

    def _vis(name, min_score=0.3):
        v = kps.get(name) or {}
        if float(v.get("score", 0.0)) < min_score:
            return False
        return 0 <= float(v.get("x", -1)) < iw and 0 <= float(v.get("y", -1)) < ih

    groups = {"head": ["nose"],
              "shoulders": ["left_shoulder", "right_shoulder"],
              "hips": ["left_hip", "right_hip"],
              "ankles": ["left_ankle", "right_ankle"]}
    missing = [g for g, names in groups.items() if not all(_vis(n) for n in names)]
    framing_ok = not any(g in ("head", "shoulders", "hips") for g in missing)
    if trace and not framing_ok:
        trace.view_lost(src=args.image, reason="out_of_frame",
                        joints_missing=missing)
    report["framing"] = {
        "ok": framing_ok, "missing": missing,
        "advice": ("person too close or off-centre: %s out of frame - step back "
                   "to 1.5-1.9 m so the whole body is visible" % "/".join(missing))
                  if not framing_ok else "full body visible"}

    # --- 3. 姿态指标 ----------------------------------------------------
    roll = gt.get("image_roll_deg")
    if roll is None:
        roll = PG.roll_from_cam_pose(T)
    ev = PR.evaluate(kps, roll_deg=float(roll))
    report["posture"] = {"image_roll_deg": round(float(roll), 2),
                         "summary": ev["summary"],
                         "flagged": [{"metric": m["metric"], "label": m["label"],
                                      "value": m["value"], "unit": m["unit"],
                                      "severity": m["severity"],
                                      "view_dependent": m["view_dependent"]}
                                     for m in ev["metrics"] if m["flagged"]],
                         "notes": ev["notes"]}

    # --- 4. 3D 定位 -----------------------------------------------------
    fit = P3D.fit_person_3d(kps, T, K, arm_base_height_m=args.arm_base_height)
    report["person_3d"] = {k: fit.get(k) for k in
                           ("ok", "position_base_m", "position_source", "body_scale",
                            "squat_est", "facing_deg", "reproj_rms_px", "fit_quality")}
    pos_xy = fit.get("position_base_m") or [0.0, 0.0]
    joints3d = joints_3d_ray_plane(kps, T, K, pos_xy)
    report["person_3d"]["joints_3d"] = joints3d

    # --- 5. 指哪个关节 ---------------------------------------------------
    # 取景不完整时指标不可信（真人首测：半身出画被判出 -87.9° 躯干前倾）
    actionable = ([m for m in ev["metrics"] if m["flagged"] and not m["view_dependent"]]
                  if framing_ok else [])
    report["posture"]["reliable"] = framing_ok
    # map a flagged asymmetry metric to the two joints it involves
    target_joints = []
    for m in actionable:
        for nm in ("shoulder", "hip", "elbow"):
            if nm in m["metric"]:
                target_joints.extend([f"left_{nm}", f"right_{nm}"])
        if "arm_drop" in m["metric"]:
            target_joints.extend(["left_elbow", "right_elbow",
                                  "left_shoulder", "right_shoulder"])
    target_joints = sorted(set(target_joints))
    if not target_joints and actionable:
        target_joints = ["left_knee"]
    report["target_joints"] = target_joints
    if trace and framing_ok:
        for m in actionable:
            trace.hint_decided(
                target_joint=(target_joints[0] if target_joints else "none"),
                metric_id=m["metric"], text=m.get("label", ""),
                policy="R2", suppressed_by=None)

    plans = []
    for jname in target_joints:
        if jname not in joints3d:
            continue
        tgt = joints3d[jname]
        center = [fit.get("position_base_m", [0, 0])[0],
                  fit.get("position_base_m", [0, 0])[1],
                  -args.arm_base_height + 0.95]
        try:
            p = PG.solve_point(g, tgt, center)
        except Exception as exc:
            plans.append({"joint": jname, "ok": False, "error": repr(exc)})
            continue
        plans.append({"joint": jname,
                      "target_xyz_base": tgt,
                      "feasible": p["feasible"],
                      "pointing_error_deg": p["pointing_error_deg"],
                      "fingertip_clearance_m": p["fingertip_clearance_m"],
                      "fingertip_to_body_axis_m": p["fingertip_to_body_axis_m"],
                      "joints_deg": p["joints_deg"],
                      "gate": p["gate"]})
    report["pointing"] = plans

    # --- 6. 影子轨迹 ----------------------------------------------------
    traj = []
    if plans:
        best = min(plans, key=lambda p: (not p.get("feasible"), p.get("pointing_error_deg", 999)))
        if best.get("feasible"):
            os.makedirs("/tmp/rehearse", exist_ok=True)
            center = [fit.get("position_base_m", [0, 0])[0],
                      fit.get("position_base_m", [0, 0])[1],
                      -args.arm_base_height + 0.95]
            sp = SP.skill_shadow_plan("/tmp/rehearse", {
                "arm": args.arm,
                "target_xyz_base": best["target_xyz_base"],
                "human_center_xyz_base": center})
            traj = [{"step": s["name"], "joints_deg": s.get("joints_deg"),
                     "duration_s": s.get("duration_s")} for s in sp.get("steps", [])]
            report["shadow"] = {"gate": sp.get("gate"), "steps": traj}
    if not framing_ok:
        if trace:
            trace.ep_end(outcome="aborted",
                         reason="framing insufficient: %s" % "/".join(missing))
        report["verdict"] = ("framing insufficient (%s out of frame) - "
                             "reposition and retry" % "/".join(missing))
    else:
        verdict = ("would point at %s" % ", ".join(
            p["joint"] for p in plans if p.get("feasible"))) if plans else "nothing actionable"
        if trace:
            trace.ep_end(outcome="completed", reason=verdict)
        report["verdict"] = verdict

    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.out:
        open(args.out, "w", encoding="utf-8").write(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
