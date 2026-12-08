#!/usr/bin/env python3
"""Posture metrics from 2D human keypoints.

Pure geometry on a dict of 2D keypoints {"name": {"x","y","score"}}.  No
model, no robot, no network - so it can be unit tested with synthetic poses.

Design rules (they are not cosmetic, they decide what is reportable):

* **Prefer left/right asymmetry over absolute angles.**  2D joint angles are
  strongly view-dependent - a frontal view (the robot looking straight at the
  person) systematically distorts them.  A *difference* between the left and
  right side cancels most of that bias, so asymmetry metrics are the ones we
  are willing to report as actionable.  Absolute-angle metrics are still
  computed but flagged `view_dependent: true` and carry an extra caveat.

* **Every threshold is a literature value, not calibrated on our data.**
  Each metric says so in its `threshold_source`.

* **The image is rolled 30-50 deg** (the wrist camera is side-mounted), so any
  "vertical" reference has to be estimated from the body itself.  We estimate
  the roll from the shoulder line and the hip line and average them; if the
  two disagree a lot the person is really asymmetric and the roll estimate is
  unreliable, which we report instead of hiding.
"""
import math

# COCO17 names we use
L = "left_"
R = "right_"

METRIC_DOC = {
    "shoulder_tilt_asymmetry": "肩高低差（左右不对称）",
    "hip_tilt_asymmetry": "髋高低差（左右不对称）",
    "arm_drop_asymmetry": "肘高低差（左右不对称）",
    "knee_gap_vs_ankle_gap": "膝间距相对踝间距（膝内扣/外翻）",
    "torso_lean_deg": "躯干前倾角（相对身体自身轴）",
    "head_forward_offset": "头前引量（头相对肩线的前伸）",
    "knee_flexion_2d_deg": "膝关节 2D 夹角（屈膝深度代理）",
    "stance_width_px": "双足间距",
}


def _pt(kps, name):
    v = kps.get(name)
    if v is None:
        return None
    try:
        return (float(v["x"]), float(v["y"]), float(v.get("score", 1.0)))
    except (KeyError, TypeError, ValueError):
        return None


def _have(kps, names):
    got = {n: _pt(kps, n) for n in names}
    if any(v is None for v in got.values()):
        return None, [n for n, v in got.items() if v is None]
    return got, []


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _angle_deg(vec):
    """Angle of a vector measured from the image vertical (down = +y)."""
    return math.degrees(math.atan2(vec[0], vec[1]))


def _mid(a, b):
    return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)


def _line_angle_deg(a, b):
    """Angle of the line a->b from horizontal, in degrees (0 = horizontal)."""
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def _metric(mid, value, unit, threshold, severity_fn, view_dependent, joints,
            source, extra=None):
    sev = severity_fn(value, threshold)
    m = {
        "metric": mid,
        "label": METRIC_DOC.get(mid, mid),
        "value": round(value, 3),
        "unit": unit,
        "threshold": threshold,
        "severity": sev,
        "flagged": sev in ("mild", "severe"),
        "view_dependent": view_dependent,
        "joints": joints,
        "threshold_source": source,
    }
    if extra:
        m.update(extra)
    return m


def rotate_points(keypoints, deg):
    """Rotate 2D points in the image plane by `deg` (CCW positive, screen y down).

    The wrist camera is side-mounted, so the whole image is rolled by 30-50 deg.
    Every "vertical" comparison has to happen in the de-rolled frame, otherwise
    a perfectly symmetric person looks wildly asymmetric.
    """
    if not deg:
        return dict(keypoints or {})
    a = math.radians(deg)
    ca, sa = math.cos(a), math.sin(a)
    pts = [(k, _pt(keypoints, k)) for k in (keypoints or {})]
    pts = [(k, v) for k, v in pts if v is not None]
    if not pts:
        return dict(keypoints or {})
    cx = sum(v[0] for _, v in pts) / len(pts)
    cy = sum(v[1] for _, v in pts) / len(pts)
    out = {}
    for k, v in pts:
        dx, dy = v[0] - cx, v[1] - cy
        out[k] = {"x": cx + dx * ca - dy * sa,
                  "y": cy + dx * sa + dy * ca,
                  "score": v[2]}
    return out


def evaluate(keypoints, min_score=0.25, roll_deg=0.0):
    """Evaluate every metric we can compute from the given 2D keypoints.

    `roll_deg` is the image roll (the camera's own tilt in the image plane).
    It is a property of the camera, not of the person, and it must be removed
    before any vertical comparison.  Pass 0 only when the image is known to be
    level.

    Returns {"ok", "metrics": [...], "summary": {...}, "notes": [...]}.
    """
    metrics = []
    notes = []
    if roll_deg:
        keypoints = rotate_points(keypoints, -roll_deg)
        notes.append("image roll %.1f deg removed before comparing verticals"
                     % roll_deg)
    kps = {k: v for k, v in (keypoints or {}).items()
           if _pt(keypoints, k) and _pt(keypoints, k)[2] >= min_score}
    dropped = [k for k in (keypoints or {})
               if k not in kps]
    if dropped:
        notes.append("keypoints below score %.2f were ignored: %s"
                     % (min_score, ", ".join(sorted(dropped))))

    # --- image roll estimate ------------------------------------------------
    sh, _ = _have(kps, [L + "shoulder", R + "shoulder"])
    hp, _ = _have(kps, [L + "hip", R + "hip"])
    shoulder_roll = _line_angle_deg(sh[L + "shoulder"], sh[R + "shoulder"]) if sh else None
    hip_roll = _line_angle_deg(hp[L + "hip"], hp[R + "hip"]) if hp else None
    roll = None
    if shoulder_roll is not None and hip_roll is not None:
        roll = 0.5 * (shoulder_roll + hip_roll)
        if abs(shoulder_roll - hip_roll) > 12.0:
            notes.append("shoulder line and hip line differ by %.1f deg - the body "
                         "really is asymmetric, so the roll estimate is unreliable"
                         % abs(shoulder_roll - hip_roll))
    else:
        roll = shoulder_roll if shoulder_roll is not None else hip_roll

    # --- asymmetry metrics (view independent) ------------------------------
    def asym(metric, jl, jr, source, mild, severe, denom=None):
        got, missing = _have(kps, [jl, jr])
        if got is None:
            notes.append("%s: missing %s" % (metric, ",".join(missing)))
            return
        gap = abs(got[jl][1] - got[jr][1])          # vertical difference
        base = denom if denom else abs(got[jl][0] - got[jr][0])
        if base < 1e-6:
            return
        ratio = gap / base
        metrics.append(_metric(metric, ratio, "ratio_of_lateral_extent",
                                {"mild": mild, "severe": severe},
                                lambda v, t: ("severe" if v >= t["severe"]
                                               else ("mild" if v >= t["mild"] else "ok")),
                                False, [jl, jr], source,
                                {"vertical_gap_px": round(gap, 1),
                                 "reference_span_px": round(base, 1)}))

    asym("shoulder_tilt_asymmetry", L + "shoulder", R + "shoulder",
         "literature value, not calibrated on our data", 0.06, 0.12)
    asym("hip_tilt_asymmetry", L + "hip", R + "hip",
         "literature value, not calibrated on our data", 0.05, 0.10)
    asym("arm_drop_asymmetry", L + "elbow", R + "elbow",
         "engineering rule (arm hanging asymmetry)", 0.15, 0.30)

    # --- knee gap vs ankle gap (needs a roughly frontal view) --------------
    got, missing = _have(kps, [L + "knee", R + "knee", L + "ankle", R + "ankle"])
    if got is None:
        notes.append("knee_gap_vs_ankle_gap: missing %s" % ",".join(missing))
    else:
        knee_gap = abs(got[L + "knee"][0] - got[R + "knee"][0])
        ankle_gap = abs(got[L + "ankle"][0] - got[R + "ankle"][0])
        if ankle_gap > 1e-6:
            val = (ankle_gap - knee_gap) / ankle_gap      # >0 : knees closer than ankles
            metrics.append(_metric("knee_gap_vs_ankle_gap", val, "fraction",
                                    {"mild": 0.15, "severe": 0.30},
                                    lambda v, t: ("severe" if v >= t["severe"]
                                                   else ("mild" if v >= t["mild"] else "ok")),
                                    True, [L + "knee", R + "knee", L + "ankle", R + "ankle"],
                                    "engineering rule, not calibrated on our data",
                                    {"knee_gap_px": round(knee_gap, 1),
                                     "ankle_gap_px": round(ankle_gap, 1),
                                     "direction": ("knees_inward" if val > 0 else "knees_outward"),
                                     "caveat": "magnitude is reliable; which knee is which "
                                               "depends on the model's front/back reading"}))
        metrics.append(_metric("stance_width_px", ankle_gap, "px", None,
                                lambda v, t: "ok", False,
                                [L + "ankle", R + "ankle"],
                                "measurement, no threshold"))

    # --- torso lean (roll corrected, but coupled with shoulder tilt) --------
    if sh and hp:
        sm = _mid(sh[L + "shoulder"], sh[R + "shoulder"])
        hm = _mid(hp[L + "hip"], hp[R + "hip"])
        vec = (sm[0] - hm[0], sm[1] - hm[1])
        # the points are already de-rolled, so measure from the de-rolled
        # image vertical directly (no second roll subtraction)
        lean = math.degrees(math.atan2(vec[0], -vec[1]))
        metrics.append(_metric("torso_lean_deg", lean, "deg",
                                {"mild": 25.0, "severe": 40.0},
                                lambda v, t: ("severe" if abs(v) >= t["severe"]
                                               else ("mild" if abs(v) >= t["mild"] else "ok")),
                                True, [L + "shoulder", R + "shoulder", L + "hip", R + "hip"],
                                "literature value (Räisänen 2018 cut-off 23.8 deg), not calibrated",
                                {"image_roll_deg": round(roll_deg, 2),
                                 "body_roll_estimate_deg": round(roll or 0.0, 2),
                                 "caveat": "roll-corrected using the body's own shoulder/hip lines; "
                                           "if the shoulders are genuinely tilted the correction "
                                           "is biased by that tilt"}))

    # --- head forward offset ----------------------------------------------
    got, missing = _have(kps, ["nose", L + "shoulder", R + "shoulder"])
    if got is None:
        notes.append("head_forward_offset: missing %s" % ",".join(missing))
    else:
        sm = _mid(got[L + "shoulder"], got[R + "shoulder"])
        sw = abs(got[L + "shoulder"][0] - got[R + "shoulder"][0])
        if sw > 1e-6:
            val = (got["nose"][0] - sm[0]) / sw
            metrics.append(_metric("head_forward_offset", val, "fraction_of_shoulder_width",
                                    {"mild": 0.30, "severe": 0.50},
                                    lambda v, t: ("severe" if abs(v) >= t["severe"]
                                                   else ("mild" if abs(v) >= t["mild"] else "ok")),
                                    True, ["nose", L + "shoulder", R + "shoulder"],
                                    "literature value, not calibrated on our data",
                                    {"caveat": "frontal view only; the robot sees the person "
                                               "obliquely, so this is indicative"}))

    # --- knee flexion (2D proxy for squat depth) ---------------------------
    for side, tag in ((L, "left"), (R, "right")):
        got, missing = _have(kps, [side + "hip", side + "knee", side + "ankle"])
        if got is None:
            notes.append("knee_flexion_2d_deg(%s): missing %s" % (tag, ",".join(missing)))
            continue
        a = (got[side + "hip"][0] - got[side + "knee"][0], got[side + "hip"][1] - got[side + "knee"][1])
        b = (got[side + "ankle"][0] - got[side + "knee"][0], got[side + "ankle"][1] - got[side + "knee"][1])
        na = math.hypot(*a)
        nb = math.hypot(*b)
        if na < 1e-6 or nb < 1e-6:
            continue
        cosv = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / (na * nb)))
        ang = math.degrees(math.acos(cosv))
        metrics.append(_metric("knee_flexion_2d_deg", ang, "deg",
                                {"mild": 0.0, "severe": 0.0},
                                lambda v, t: "ok", True,
                                [side + "hip", side + "knee", side + "ankle"],
                                "measurement, no threshold",
                                {"side": tag,
                                 "caveat": "2D angle, distorted by view; usable as a relative "
                                           "signal between frames of the same view"}))

    flagged = [m for m in metrics if m["flagged"]]
    actionable = [m for m in flagged if not m["view_dependent"]]
    summary = {
        "metrics_computed": len(metrics),
        "flagged": len(flagged),
        "actionable_flagged": len(actionable),
        "actionable_metrics": [m["metric"] for m in actionable],
        "view_dependent_flagged": [m["metric"] for m in flagged if m["view_dependent"]],
    }
    return {
        "ok": True,
        "image_roll_deg": round(float(roll_deg), 2),
        "metrics": metrics,
        "summary": summary,
        "notes": notes,
        "policy": ("only view-independent (asymmetry) metrics are treated as "
                   "actionable; view-dependent ones are reported as indicative"),
    }
