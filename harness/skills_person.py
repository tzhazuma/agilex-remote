#!/usr/bin/env python3
"""Human-pointing skills: survey, point, and a shadow trajectory.

All three are READ-ONLY: they compute joint angles and safety numbers and
write a JSON/JSONL log.  They never touch the control lease, never POST a
motion, and never move the robot.  Turning a plan into motion is a separate,
explicitly authorised step.

Frames
------
Everything is expressed in the **arm's own base_link frame** (origin at the
shoulder).  The arm's mounting pose inside the robot chassis is not known, so
these skills make no claim about chassis-frame coordinates or about where the
person is in the room; the caller supplies the person position in this frame.

Assets
------
assets/kinematics/ holds the robot's own piper_kinematics.py and
piper_description.urdf (the URDF sha256 is verified inside that module).
geometry.json holds the camera intrinsics; the hand-eye solutions live in
../realtest-20261129/.
"""
import json
import os
import time

import numpy as np

import skills as SK

HERE = os.path.dirname(os.path.abspath(__file__))
HOME_Q_DEG = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]   # fallback "now" pose

try:
    import person_geometry as PG
    _GEOM_ERROR = None
except Exception as exc:                                    # pragma: no cover
    PG = None
    _GEOM_ERROR = repr(exc)

try:
    import posture_rules as PR
    _RULES_ERROR = None
except Exception as exc:                                    # pragma: no cover
    PR = None
    _RULES_ERROR = repr(exc)


def _geom(arm):
    if PG is None:
        return None, {"ok": False, "error": "person_geometry unavailable: %s" % _GEOM_ERROR}
    try:
        return PG.ArmGeometry(arm), None
    except Exception as exc:
        return None, {"ok": False, "error": "geometry load failed: %r" % (exc,)}


def _write(out_dir, name, obj):
    SK._save(out_dir, name, json.dumps(obj, ensure_ascii=False, indent=2).encode())


def _vec3(v):
    a = np.asarray(v, dtype=float)
    if a.shape != (3,) or not np.all(np.isfinite(a)):
        raise ValueError("expected 3 finite numbers")
    return a


def _q_vec(g, q_deg):
    """Joint vector in radians, checked against the URDF limits."""
    q = np.asarray(q_deg, dtype=float).reshape(-1)
    if q.shape != (6,) or not np.all(np.isfinite(q)):
        raise ValueError("after q_deg must contain 6 finite numbers")
    q = np.radians(q)
    if np.any(q < g.kin.lower - 1e-6) or np.any(q > g.kin.upper + 1e-6):
        raise ValueError("after q_deg violates the URDF joint limits")
    return q


def _resolve_after(arm, args, planned_end):
    """Resolve the FK start pose for a plan from the `after` argument.

    ``after`` is one of:
      * ``"now"``           - the arm's live joint angles;
      * ``"planned_end"``   - the end pose of the previous plan (`planned_end`);
      * ``{"q_deg": [...]}`` - an explicit 6-joint pose.

    Returns (q_deg, source, error).
    """
    after = args.get("after", "now")
    if isinstance(after, dict):
        q = after.get("q_deg")
        if q is None:
            return None, "explicit", "after dict must carry q_deg"
        return q, "explicit", None
    if after == "planned_end":
        if not isinstance(planned_end, dict):
            return None, "planned_end", "after='planned_end' needs a planned_end argument"
        node = planned_end.get(arm)
        if isinstance(node, dict) and node.get("q_deg") is not None:
            return node["q_deg"], "planned_end", None
        if planned_end.get("q_deg") is not None:
            return planned_end["q_deg"], "planned_end", None
        return None, "planned_end", "planned_end has no q_deg for arm %r" % arm
    if after == "now":
        try:
            st = SK.get_status()
            for a in st.get("arms", []):
                if a.get("side") == arm:
                    if a.get("joints_deg"):
                        return a["joints_deg"], "now", None
                    if a.get("home_deg"):
                        return a["home_deg"], "now_home_fallback", None
        except Exception:
            pass
        # the plan stays usable without the live link: the arm's declared home
        # pose is the honest stand-in for "where it is now"
        return HOME_Q_DEG, "now_home_fallback", None
    return None, after, "after must be 'now', 'planned_end' or {'q_deg': [6]}"


def _refine_around(g, q, n, scale, rng):
    span = (g.kin.upper - g.kin.lower) * scale
    return np.clip(q[None, :] + rng.normal(0, 1, size=(n, 6)) * span,
                   g.kin.lower, g.kin.upper)


def _solve_point_from(g, target, center, body_r, body_h, start_q_rad=None,
                      cfg=None):
    """Pointing solve that prefers solutions reachable from `start_q_rad`.

    Same objective and safety gates as `person_geometry.solve_point`, but the
    score adds a small penalty on joint travel from the start pose.  That is
    what makes `after` meaningful: the planner continues from where the arm
    actually is instead of jumping to an unrelated branch.
    """
    cfg = dict(PG.DEFAULTS, **(cfg or {}))
    rng = np.random.default_rng(cfg["seed"])
    target = np.asarray(target, dtype=float)
    center = np.asarray(center, dtype=float)
    axis_xy = center[:2]
    axis_z = (center[2] - body_h, center[2] + body_h)
    bubble = cfg["bubble_radius_m"]
    min_clear = cfg["min_clearance_m"]
    travel_w = float(cfg.get("travel_weight_deg", 0.35))

    def evaluate(Q):
        T6 = g.batch_fk(Q)
        tip, tool = g.fingertips(T6, cfg["finger_len_m"])
        to = target[None, :] - tip
        n = np.maximum(np.linalg.norm(to, axis=1), 1e-9)
        cos = np.clip(np.einsum("ni,ni->n", tool, to / n[:, None]), -1, 1)
        ang = np.degrees(np.arccos(cos))
        radial = np.hypot(tip[:, 0] - axis_xy[0], tip[:, 1] - axis_xy[1])
        below = tip[:, 2] < axis_z[0]
        above = tip[:, 2] > axis_z[1]
        d_axis = np.where(below, np.hypot(radial, tip[:, 2] - axis_z[0]),
                          np.where(above, np.hypot(radial, tip[:, 2] - axis_z[1]), radial))
        clearance = d_axis - body_r
        reach = np.linalg.norm(T6[:, :3, 3], axis=1)
        good = (d_axis >= bubble) & (clearance >= min_clear) & \
               (reach <= g.kin.reach_bound) & (ang <= 15.0)
        if start_q_rad is not None:
            travel = np.degrees(np.mean(np.abs(Q - start_q_rad[None, :]), axis=1))
        else:
            travel = np.zeros(len(Q))
        return ang, tip, tool, d_axis, clearance, reach, good, travel

    def candidate(Q, i, fields):
        ang, tip, tool, d_axis, clear, reach, good, travel = fields
        return {"q": Q[i].copy(), "ang": float(ang[i]), "good": bool(good[i]),
                "tip": tip[i].copy(), "tool": tool[i].copy(),
                "d_axis": float(d_axis[i]), "clear": float(clear[i]),
                "reach": float(reach[i]), "travel": float(travel[i])}

    best = None            # best feasible candidate by (angle + travel)
    best_any = None        # best candidate even if the gates fail
    n = cfg["n_samples"]
    for rnd in range(cfg["refine_rounds"] + 1):
        if rnd == 0:
            Q = g.kin.lower + rng.random((n, 6)) * (g.kin.upper - g.kin.lower)
            if start_q_rad is not None:
                Q = np.vstack([Q, start_q_rad[None, :]])
        else:
            if best_any is None:
                break
            anchor = best["q"] if best is not None else best_any["q"]
            Q = _refine_around(g, anchor, max(20000, n // 6), 0.18 ** rnd, rng)
            if start_q_rad is not None:
                Q = np.vstack([Q, _refine_around(g, start_q_rad,
                                                 max(20000, n // 6), 0.25, rng)])
        fields = evaluate(Q)
        ang, _tip, _tool, _d, _c, _r, good, travel = fields
        score = ang + travel_w * travel
        score = np.where(good, score, 1e6)
        i = int(np.argmin(score))
        if score[i] < 1e6:
            c = candidate(Q, i, fields)
            if best is None or score[i] < best["score"]:
                c["score"] = float(score[i])
                best = c
        j = int(np.argmin(ang + travel_w * travel))
        c = candidate(Q, j, fields)
        c["score"] = float(ang[j] + travel_w * travel[j])
        if best_any is None or c["score"] < best_any["score"]:
            best_any = c
        if best is not None and best["ang"] < 0.5 and rnd == 0:
            break

    chosen = best if best is not None else best_any
    if chosen is None:
        return {"ok": False, "error": "pointing solve produced no candidate"}
    start_ang = None
    if start_q_rad is not None:
        f = evaluate(start_q_rad[None, :])
        start_ang = round(float(f[0][0]), 3)
    T6 = g.kin.fk(chosen["q"])
    return {
        "ok": True,
        "arm": g.arm,
        "feasible": bool(chosen["good"]),
        "joints_deg": [round(float(x), 2) for x in np.degrees(chosen["q"])],
        "pointing_error_deg": round(chosen["ang"], 3),
        "fingertip_base_m": [round(float(x), 4) for x in chosen["tip"]],
        "tool_axis_base": [round(float(x), 4) for x in chosen["tool"]],
        "fingertip_to_body_axis_m": round(chosen["d_axis"], 4),
        "fingertip_clearance_m": round(chosen["clear"], 4),
        "link6_reach_m": round(chosen["reach"], 4),
        "reach_bound_m": round(float(g.kin.reach_bound), 4),
        "travel_from_start_deg": (round(chosen["travel"], 2)
                                  if start_q_rad is not None else None),
        "start_pose_pointing_error_deg": start_ang,
        "gate": {
            "bubble_radius_m": bubble,
            "min_clearance_m": min_clear,
            "outside_bubble": bool(chosen["d_axis"] >= bubble),
            "clearance_ok": bool(chosen["clear"] >= min_clear),
            "within_reach": bool(chosen["reach"] <= g.kin.reach_bound),
            "pointing_ok": bool(chosen["ang"] <= 15.0),
            "pass": bool(chosen["good"]),
        },
        "assumptions": {
            "frame": "arm base_link (chassis mounting pose NOT known)",
            "human_model": "vertical cylinder r=%.3f h=%.3f" % (body_r, 2 * body_h),
            "objective": "minimise pointing error + %.2f deg per deg of joint travel"
                         % travel_w,
        },
    }


def skill_survey_plan(out_dir, args):
    """Return an arm pose whose wrist camera looks at a standing person.

    The global cameras (cam4 BRIO, cam12 RealSense) are absent hardware on
    this robot; the wrist camera is the only camera present.  Parking the arm
    in a survey pose is therefore how the robot gets a view of the person at
    all.  Read-only: returns J1-J6 plus the measured framing.
    """
    arm = str(args.get("arm", "left"))
    if arm not in ("left", "right"):
        return {"ok": False, "error": "arm must be left or right"}
    distance = float(args.get("distance_m", 1.70))
    azimuth = float(args.get("azimuth_deg", 0.0))
    g, err = _geom(arm)
    if g is None:
        return err
    t0 = time.time()
    try:
        out = PG.solve_survey(g, distance, azimuth)
    except Exception as exc:
        return {"ok": False, "error": repr(exc)}
    out["elapsed_s"] = round(time.time() - t0, 3)
    out["inputs"] = {"arm": arm, "distance_m": distance, "azimuth_deg": azimuth}
    out["motion_performed"] = False
    _write(out_dir, "survey_plan.json", out)
    return out


def skill_point_target(out_dir, args, planned_end=None):
    """Return an arm pose whose fingertip points at a 3D point on a person.

    The person is modelled as a vertical cylinder; the fingertip must stay
    outside the safety bubble around the body axis and keep a minimum
    clearance from the body surface.  Read-only: returns J1-J6 plus the
    measured safety numbers.

    `after` chooses the FK start pose the solver continues from:
    ``"now"`` (live arm), ``"planned_end"`` (the `planned_end` argument, as
    returned by a previous plan) or ``{"q_deg": [6]}`` (explicit).  The solve
    keeps the same safety gates and prefers solutions near that start pose.
    """
    arm = str(args.get("arm", "left"))
    if arm not in ("left", "right"):
        return {"ok": False, "error": "arm must be left or right"}
    try:
        target = _vec3(args["target_xyz_base"])
        center = _vec3(args["human_center_xyz_base"])
    except KeyError as exc:
        return {"ok": False, "error": "missing argument %s" % exc}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    body_r = float(args.get("body_radius_m", 0.15))
    body_h = float(args.get("body_half_height_m", 0.45))
    g, err = _geom(arm)
    if g is None:
        return err
    start_q, start_src, aerr = _resolve_after(arm, args, planned_end)
    if aerr:
        return {"ok": False, "error": aerr}
    try:
        q0 = _q_vec(g, start_q)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    t0 = time.time()
    try:
        out = _solve_point_from(g, target, center, body_r, body_h, start_q_rad=q0)
    except Exception as exc:
        return {"ok": False, "error": repr(exc)}
    out["elapsed_s"] = round(time.time() - t0, 3)
    out["after"] = args.get("after", "now")
    out["start_from"] = {"source": start_src,
                         "q_deg": [round(float(x), 2) for x in np.degrees(q0)]}
    out["inputs"] = {"arm": arm, "target_xyz_base": list(target),
                     "human_center_xyz_base": list(center),
                     "body_radius_m": body_r, "body_half_height_m": body_h,
                     "after": args.get("after", "now")}
    out["motion_performed"] = False
    _write(out_dir, "point_target.json", out)
    return out


def skill_shadow_plan(out_dir, args, planned_end=None):
    """Full shadow trajectory: guard -> point -> hold -> return.

    Nothing is executed.  The trajectory is written as JSONL so it can be
    replayed, diffed against a later run, or fed to the simulator, without
    the robot ever moving.

    The receipt carries `ends`, the pose the plan finishes in, so a follow-up
    `point_target(after="planned_end")` can continue from it without reading
    the robot: ``{"left": {"q_deg": [...]}}`` (a chassis end is passed through
    when declared).  `ends_source` is ``declared`` when the caller supplied
    `ends`, otherwise ``inferred`` from the return-to-home step.
    """
    arm = str(args.get("arm", "left"))
    if arm not in ("left", "right"):
        return {"ok": False, "error": "arm must be left or right"}
    try:
        target = _vec3(args["target_xyz_base"])
        center = _vec3(args["human_center_xyz_base"])
    except KeyError as exc:
        return {"ok": False, "error": "missing argument %s" % exc}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    hold_s = float(args.get("hold_s", 2.0))
    g, err = _geom(arm)
    if g is None:
        return err

    # guard / return pose: the arm's own home pose, read from the robot
    home = None
    try:
        st = SK.get_status()
        for a in st.get("arms", []):
            if a.get("side") == arm:
                home = a.get("home_deg")
                break
    except Exception:
        home = None
    if not home:
        home = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]
    home = [round(float(x), 2) for x in home]

    t0 = time.time()
    try:
        q0 = _q_vec(g, home)
        point = _solve_point_from(g, target, center,
                                  float(args.get("body_radius_m", 0.15)),
                                  float(args.get("body_half_height_m", 0.45)),
                                  start_q_rad=q0)
    except Exception as exc:
        return {"ok": False, "error": repr(exc)}
    if not point.get("ok"):
        return point

    steps = [
        {"name": "guard", "joints_deg": home,
         "note": "home pose, camera not yet on the person"},
        {"name": "point", "joints_deg": point["joints_deg"],
         "pointing_error_deg": point["pointing_error_deg"],
         "clearance_m": point["fingertip_clearance_m"],
         "note": "fingertip aims at the target; stays outside the safety bubble"},
        {"name": "hold", "duration_s": hold_s, "note": "hold the pointing pose"},
        {"name": "return", "joints_deg": home,
         "note": "back to home"},
    ]
    gate = point["gate"]
    lines = []
    for s in steps:
        lines.append(json.dumps({"t": s.get("name"), "arm": arm, **s}, ensure_ascii=False))
    path = os.path.join(out_dir, "shadow_plan.jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    declared = args.get("ends")
    if isinstance(declared, dict) and declared:
        ends, ends_source = declared, "declared"
    else:
        ends = {arm: {"q_deg": home}}
        if args.get("chassis_end") is not None:
            ends["chassis"] = args["chassis_end"]
        ends_source = "inferred"

    out = {
        "ok": True, "arm": arm,
        "steps": steps,
        "ends": ends,
        "ends_source": ends_source,
        "gate": gate,
        "feasible": point["feasible"],
        "pointing_error_deg": point["pointing_error_deg"],
        "fingertip_clearance_m": point["fingertip_clearance_m"],
        "elapsed_s": round(time.time() - t0, 3),
        "trajectory_file": path,
        "planned_end_received": planned_end is not None,
        "motion_performed": False,
        "note": "shadow only - no joint command was sent to the robot",
    }
    _write(out_dir, "shadow_plan.json", out)
    return out


# --- 2D pose backend (runs in its own venv, on the robot) ----------------
POSE_RUNTIME = os.environ.get("POSE_RUNTIME", "/home/agilex/tpose_assist/pose_runtime")


def _pose_backend(image_path):
    """Run the 2D pose backend on one image; returns its JSON or an error."""
    import subprocess
    py = os.path.join(POSE_RUNTIME, "venv", "bin", "python")
    script = os.path.join(POSE_RUNTIME, "pose_infer.py")
    if not (os.path.exists(py) and os.path.exists(script)):
        return None, ("pose runtime not installed at %s" % POSE_RUNTIME)
    try:
        p = subprocess.run([py, script, image_path], capture_output=True, timeout=120)
    except Exception as exc:
        return None, "pose backend failed: %r" % (exc,)
    if p.returncode != 0:
        return None, "pose backend exited %d: %s" % (p.returncode, p.stderr.decode()[-200:])
    try:
        return json.loads(p.stdout.decode()), None
    except Exception as exc:
        return None, "pose backend returned non-json: %r" % (exc,)


def skill_person_pose(out_dir, args):
    """Detect a person and their 17 COCO keypoints in a wrist-camera frame.

    Backend: YOLOX-s (person boxes) + RTMPose-m (keypoints), official MMPose
    ONNX exports, run on the robot's CPU through a separate virtualenv so a
    broken model can never take the bridge down.  Read-only.

    Give either `cam` (0 = right wrist, 2 = left wrist) or `image_path` for a
    local file (used to score AR composites against their ground truth).
    """
    cam = args.get("cam")
    image_path = args.get("image_path")
    if image_path is None and cam is None:
        return {"ok": False, "error": "give cam (0 or 2) or image_path"}
    if image_path is None:
        cam = int(cam)
        if cam not in (0, 2):
            return {"ok": False, "error": "only the wrist cameras 0 and 2 are allowed"}
        jpg = SK.get_frame(cam)
        if not jpg or jpg[:2] != bytes((0xff, 0xd8)):
            return {"ok": False, "error": "no jpeg from cam %d" % cam}
        SK._save(out_dir, "cam%d.jpg" % cam, jpg)
        image_path = os.path.join(out_dir, "cam%d.jpg" % cam)
    if not os.path.exists(str(image_path)):
        return {"ok": False, "error": "image not found: %s" % image_path}

    t0 = time.time()
    res, err = _pose_backend(str(image_path))
    if err:
        return {"ok": False, "error": err}
    out = {
        "ok": True,
        "image": str(image_path),
        "count": res.get("count", 0),
        "people": res.get("people", []),
        "keypoint_set": res.get("keypoint_set", "coco17_body7"),
        "timing_s": res.get("timing_s"),
        "backend": res.get("models"),
        "elapsed_s": round(time.time() - t0, 3),
        "motion_performed": False,
        "note": ("2D keypoints only - no metric claim; converting them to 3D "
                 "needs a depth channel, which is not wired up yet"),
    }
    _write(out_dir, "person_pose.json", out)
    return out


def skill_posture_eval(out_dir, args):
    """Judge which part of a person's movement looks wrong.

    Runs the 2D pose backend (YOLOX + RTMPose) on a wrist-camera frame or a
    local image, then applies the posture rule set to the detected keypoints.

    Only view-independent metrics (left/right asymmetry) are reported as
    *actionable*; absolute-angle metrics are view dependent and are returned
    as indicative only.  Every threshold is a literature value that has NOT
    been calibrated on our own data - the report says so explicitly.

    Read-only: no motion, no lease.
    """
    if PR is None:
        return {"ok": False, "error": "posture_rules unavailable: %s" % _RULES_ERROR}
    cam = args.get("cam")
    image_path = args.get("image_path")
    if image_path is None and cam is None:
        return {"ok": False, "error": "give cam (0 or 2) or image_path"}
    if image_path is None:
        cam = int(cam)
        if cam not in (0, 2):
            return {"ok": False, "error": "only the wrist cameras 0 and 2 are allowed"}
        jpg = SK.get_frame(cam)
        if not jpg or jpg[:2] != bytes((0xff, 0xd8)):
            return {"ok": False, "error": "no jpeg from cam %d" % cam}
        SK._save(out_dir, "cam%d.jpg" % cam, jpg)
        image_path = os.path.join(out_dir, "cam%d.jpg" % cam)
    if not os.path.exists(str(image_path)):
        return {"ok": False, "error": "image not found: %s" % image_path}

    t0 = time.time()
    res, err = _pose_backend(str(image_path))
    if err:
        return {"ok": False, "error": err}
    people = res.get("people", [])
    if not people:
        out = {"ok": True, "image": str(image_path), "count": 0, "people": [],
               "metrics": [], "summary": {"metrics_computed": 0, "flagged": 0,
                                          "actionable_flagged": 0,
                                          "actionable_metrics": [],
                                          "view_dependent_flagged": []},
               "notes": ["no person detected in this frame"],
               "elapsed_s": round(time.time() - t0, 3),
               "motion_performed": False}
        _write(out_dir, "posture_eval.json", out)
        return out

    # --- image roll: a property of the camera, not of the person ------------
    roll = args.get("image_roll_deg")
    roll_source = "explicit"
    if roll is None and image_path is not None:
        # an AR composite ships its camera pose in a sibling groundtruth json.
        # The AR image is <tag>_ar.jpg and the ground truth <tag>_groundtruth.json,
        # so try a few spellings.
        base = str(image_path)
        stem = base[:-4] if base.lower().endswith(".jpg") else base
        cands = [stem + "_groundtruth.json"]
        if stem.endswith("_ar"):
            cands.append(stem[:-3] + "_groundtruth.json")
        cands.append(stem.replace("_ar", "") + "_groundtruth.json")
        for cand in cands:
            if not os.path.exists(cand):
                continue
            try:
                gt = json.loads(open(cand, encoding="utf-8").read())
                T = gt.get("T_base_link_cam")
                if T is not None and PG is not None:
                    roll = PG.roll_from_cam_pose(T)
                    roll_source = "groundtruth camera pose (%s)" % os.path.basename(cand)
                    break
            except Exception:
                roll = None
    if roll is None and cam is not None:
        try:
            st = SK.get_status()
            for a in st.get("arms", []):
                if a.get("side") == ("right" if cam == 0 else "left"):
                    if PG is not None:
                        roll = PG.ArmGeometry("right" if cam == 0 else "left").camera_roll_deg(
                            np.radians(a["joints_deg"]))
                        roll_source = "live camera pose (FK + hand-eye)"
                    break
        except Exception:
            roll = None
    if roll is None:
        roll = 0.0
        roll_source = "assumed level (not compensated)"

    idx = int(args.get("person_index", 0))
    if idx < 0 or idx >= len(people):
        return {"ok": False, "error": "person_index %d out of range (%d detected)"
                % (idx, len(people))}
    person = people[idx]
    ev = PR.evaluate(person.get("keypoints", {}), roll_deg=float(roll))
    out = {
        "ok": True,
        "image": str(image_path),
        "count": len(people),
        "person_index": idx,
        "box": person.get("box"),
        "box_score": person.get("score"),
        "mean_keypoint_score": person.get("mean_joint_score"),
        "metrics": ev["metrics"],
        "summary": ev["summary"],
        "image_roll_deg": round(float(roll), 2),
        "image_roll_source": roll_source,
        "notes": ev["notes"],
        "policy": ev["policy"],
        "pose_timing_s": res.get("timing_s"),
        "elapsed_s": round(time.time() - t0, 3),
        "motion_performed": False,
    }
    _write(out_dir, "posture_eval.json", out)
    return out


def skill_person_3d(out_dir, args):
    """Locate a person in metres, in the arm's base_link frame, without depth.

    The person stands on the floor, so the ray through the ankle keypoints
    crossed with the ankle-height plane gives the ground position directly.
    The height and the facing come from a canonical-body fit and are advisory.

    Read-only.  The output is in the **arm's own base_link frame**; the arm's
    mounting pose inside the chassis is not known, so this is not a chassis
    coordinate.
    """
    try:
        import person_3d as P3D
    except Exception as exc:
        return {"ok": False, "error": "person_3d unavailable: %r" % (exc,)}
    cam = args.get("cam")
    image_path = args.get("image_path")
    if image_path is None and cam is None:
        return {"ok": False, "error": "give cam (0 or 2) or image_path"}
    if image_path is None:
        cam = int(cam)
        if cam not in (0, 2):
            return {"ok": False, "error": "only the wrist cameras 0 and 2 are allowed"}
        jpg = SK.get_frame(cam)
        if not jpg or jpg[:2] != bytes((0xff, 0xd8)):
            return {"ok": False, "error": "no jpeg from cam %d" % cam}
        SK._save(out_dir, "cam%d.jpg" % cam, jpg)
        image_path = os.path.join(out_dir, "cam%d.jpg" % cam)
    if not os.path.exists(str(image_path)):
        return {"ok": False, "error": "image not found: %s" % image_path}

    # the camera pose (needed for the projection) comes from the live arm pose
    # or from the AR frame's ground truth
    T = None
    if cam is not None:
        try:
            st = SK.get_status()
            side = "right" if cam == 0 else "left"
            for a in st.get("arms", []):
                if a.get("side") == side:
                    g = PG.ArmGeometry(side)
                    T = g.camera_pose(np.radians(a["joints_deg"]))
                    break
        except Exception:
            T = None
    if T is None:
        base = str(image_path)
        stem = base[:-4] if base.lower().endswith(".jpg") else base
        cands = [stem + "_groundtruth.json"]
        if stem.endswith("_ar"):
            cands.append(stem[:-3] + "_groundtruth.json")
        for cand in cands:
            if os.path.exists(cand):
                try:
                    gt = json.loads(open(cand, encoding="utf-8").read())
                    if gt.get("T_base_link_cam"):
                        T = np.asarray(gt["T_base_link_cam"], dtype=float)
                        break
                except Exception:
                    T = None
    if T is None:
        return {"ok": False, "error": "camera pose unavailable (need a live arm pose "
                                      "or an AR frame with a ground truth json)"}

    geo = json.loads(open(os.path.join(HERE, "geometry.json"), encoding="utf-8").read())
    cam_key = "0" if cam == 0 else "2"
    K = np.asarray(geo["cameras"][cam_key]["K"], dtype=float)

    res, err = _pose_backend(str(image_path))
    if err:
        return {"ok": False, "error": err}
    people = res.get("people", [])
    if not people:
        out = {"ok": True, "image": str(image_path), "count": 0, "position_base_m": None,
               "note": "no person detected in this frame", "motion_performed": False}
        _write(out_dir, "person_3d.json", out)
        return out
    person = max(people, key=lambda p: p["score"])
    fit = P3D.fit_person_3d(person.get("keypoints", {}), T, K,
                             arm_base_height_m=float(args.get("arm_base_height_m", 1.05)))
    out = {
        "ok": bool(fit.get("ok")),
        "image": str(image_path),
        "count": len(people),
        "position_base_m": fit.get("position_base_m"),
        "position_source": fit.get("position_source"),
        "height_est_m": fit.get("height_est_m"),
        "facing_deg": fit.get("facing_deg"),
        "facing_yaw_deg": fit.get("facing_yaw_deg"),
        "facing_yaw": fit.get("facing_yaw"),
        "posture_class": fit.get("posture_class"),
        "posture": fit.get("posture"),
        "dist_source": fit.get("dist_source"),
        "dist_from_bone_m": fit.get("dist_from_bone_m"),
        "dist_ankle_plane_m": fit.get("dist_ankle_plane_m"),
        "dist_agreement_m": fit.get("dist_agreement_m"),
        "observability": fit.get("observability"),
        "reproj_rms_px": fit.get("reproj_rms_px"),
        "fit_quality": fit.get("fit_quality"),
        "features_used": fit.get("features_used"),
        "sensitivity": fit.get("sensitivity"),
        "mean_keypoint_score": person.get("mean_joint_score"),
        "pose_timing_s": res.get("timing_s"),
        "motion_performed": False,
        "caveats": [
            "frame: arm base_link (the arm's mounting pose in the chassis is unknown)",
            "monocular: no depth channel is used",
            "needs the ankles to be detected; if the head is out of frame the "
            "ankle keypoints degrade and the position error grows",
            "all thresholds and the body-size prior are uncalibrated on our data",
            "facing_yaw and posture_class come from the reconstructed joints and "
            "are advisory: they are labelled degraded / confidence where weak",
        ],
    }
    if not fit.get("ok"):
        out["error"] = fit.get("error")
    _write(out_dir, "person_3d.json", out)
    return out


READ_ONLY = {"survey_plan": skill_survey_plan,
             "point_target": skill_point_target,
             "shadow_plan": skill_shadow_plan,
             "person_pose": skill_person_pose,
             "posture_eval": skill_posture_eval,
             "person_3d": skill_person_3d}
MOTION = {}
