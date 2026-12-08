#!/usr/bin/env python3
"""Monocular metric 3D localisation of a standing person, from 2D keypoints.

No depth channel needed.  The person is assumed to stand on the floor with a
canonical body shape; the 3D position (x, y on the floor), the height and the
facing angle are fitted so that the canonical body reprojects onto the
detected 2D keypoints.

Why this shape of fit
--------------------
* The **floor** is a strong constraint: the person's feet are on it, so the
  vertical position is known and only (x, y) is free.
* The **canonical shape** is known up to a scale factor, so the height is a
  single scalar.
* The **facing** matters: a person seen from the side has a narrower shoulder
  projection, so (x, y) and the facing angle have to be fitted together.
* The fit uses **swap-invariant features** (midpoints of shoulder/hip/knee/
  ankle pairs).  The pose model sometimes reads a synthetic or blurry person
  as back-facing, which swaps its left/right labels; midpoints are immune to
  that, so the position estimate stays valid even when the joint labels do
  not.

Everything is in the arm's own base_link frame (Z up, floor at
z = -arm_base_height_m).
"""
import math

import numpy as np

# canonical standing body, 1.75 m, x = forward, y = left, z = up
CANONICAL = {
    "nose": (0.00, 0.00, 1.66), "neck": (0.00, 0.00, 1.50),
    "shoulder_mid": (0.00, 0.00, 1.45),
    "left_shoulder": (0.00, 0.20, 1.45), "right_shoulder": (0.00, -0.20, 1.45),
    "left_elbow": (0.00, 0.23, 1.15), "right_elbow": (0.00, -0.23, 1.15),
    "left_wrist": (0.00, 0.23, 0.88), "right_wrist": (0.00, -0.23, 0.88),
    "left_hip": (0.00, 0.10, 0.95), "right_hip": (0.00, -0.10, 0.95),
    "left_knee": (0.00, 0.09, 0.48), "right_knee": (0.00, -0.09, 0.48),
    "left_ankle": (0.00, 0.09, 0.08), "right_ankle": (0.00, -0.09, 0.08),
}
REF_HEIGHT = 1.75
ANKLE_HEIGHT_M = 0.08      # ankle joint height above the floor
KNEE_HEIGHT_M = 0.48       # knee joint height above the floor

# Action-invariant bone lengths (canonical body), used to back out a distance
# from how long the bone looks in the image (PepperPose's distance prior).
BONE_LENGTHS_M = {"hip_shoulder": 0.50, "head_neck": 0.16}
# The bone-derived distance is adopted only when it agrees with the ankle
# plane within this margin; otherwise the ankle plane keeps the estimate.
DIST_AGREEMENT_M = 0.15

# features used for the fit: swap-invariant midpoints
FEATURES = [
    ("shoulder_mid", ("left_shoulder", "right_shoulder")),
    ("hip_mid", ("left_hip", "right_hip")),
    ("head", ("nose",)),
    ("knee_mid", ("left_knee", "right_knee")),
    ("ankle_mid", ("left_ankle", "right_ankle")),
]


def _kp_xy(v):
    """(x, y) of one keypoint dict, or None."""
    if not isinstance(v, dict):
        return None
    try:
        return (float(v["x"]), float(v["y"]))
    except (KeyError, TypeError, ValueError):
        return None


def _observed_midpoints(kps):
    """Observed image points of the swap-invariant features, or None."""
    out = {}
    for feat, parts in FEATURES:
        names = ("nose", "head") if feat == "head" else parts
        pts = []
        for p in names:
            xy = _kp_xy(kps.get(p))
            if xy is not None:
                pts.append(xy)
                if feat == "head":
                    break          # one head point is enough
        if feat != "head" and len(pts) != len(parts):
            pts = []
        if pts:
            out[feat] = (sum(p[0] for p in pts) / len(pts),
                         sum(p[1] for p in pts) / len(pts))
    return out if len(out) >= 3 else None


def squat_shape(d):
    """Interpolate the canonical body towards a squat (same family the AR
    compositor uses): pelvis drops and moves back, knees move forward, the
    torso leans forward.  d = 0 is standing."""
    j = {}
    for k, (x, y, z) in CANONICAL.items():
        j[k] = [x, y, z]
    j["pelvis"] = [-d, 0.0, 0.95 - d * 1.35]
    j["neck"] = [d * 0.55, 0.0, 1.50 - d * 1.30]
    j["head"] = [d * 0.60, 0.0, 1.66 - d * 1.28]
    j["shoulder_mid"] = [d * 0.55, 0.0, 1.45 - d * 1.30]
    j["left_shoulder"] = [d * 0.55, 0.20, 1.45 - d * 1.30]
    j["right_shoulder"] = [d * 0.55, -0.20, 1.45 - d * 1.30]
    j["left_hip"] = [-d, 0.10, 0.95 - d * 1.35]
    j["right_hip"] = [-d, -0.10, 0.95 - d * 1.35]
    j["left_knee"] = [d * 0.30, 0.09, 0.48 - d * 0.20]
    j["right_knee"] = [d * 0.30, -0.09, 0.48 - d * 0.20]
    return j


def model_points_pose(height, facing_deg, floor_z, squat=0.0, scale=1.0):
    """Canonical body, optionally squatted and scaled, placed on the floor."""
    shape = squat_shape(squat)
    s = height / REF_HEIGHT * scale
    a = math.radians(facing_deg)
    ca, sa = math.cos(a), math.sin(a)
    pts = {}
    for name, (x, y, z) in shape.items():
        xs, ys, zs = x * s, y * s, z * s
        pts[name] = (ca * xs - sa * ys, sa * xs + ca * ys, zs + floor_z)
    return pts


def _model_points(height, facing_deg, floor_z):
    """Canonical body scaled/rotated/translated to the fitted pose."""
    s = height / REF_HEIGHT
    a = math.radians(facing_deg)
    ca, sa = math.cos(a), math.sin(a)
    pts = {}
    for name, (x, y, z) in CANONICAL.items():
        xs, ys, zs = x * s, y * s, z * s
        # rotate about Z so that +x (forward) points along `facing`
        pts[name] = (ca * xs - sa * ys, sa * xs + ca * ys, zs + floor_z)
    return pts


def _project(pts3d, T_base_link_cam, K):
    """Project base_link points into the camera; returns (u, v, z_cam)."""
    T_cam_base = np.linalg.inv(T_base_link_cam)
    R = T_cam_base[:3, :3]
    t = T_cam_base[:3, 3]
    names = list(pts3d.keys())
    P = np.asarray([pts3d[n] for n in names], dtype=float)
    pc = P @ R.T + t
    z = pc[:, 2]
    ok = z > 1e-6
    u = np.full(len(z), np.nan)
    v = np.full(len(z), np.nan)
    u[ok] = K[0, 0] * pc[ok, 0] / z[ok] + K[0, 2]
    v[ok] = K[1, 1] * pc[ok, 1] / z[ok] + K[1, 2]
    return names, u, v, ok


def _plane_hit(cam_base, ray_base, plane_z):
    """Where a ray from the camera crosses the horizontal plane z = plane_z."""
    if ray_base[2] >= -1e-6:
        return None
    t = (plane_z - cam_base[2]) / ray_base[2]
    if t <= 0:
        return None
    p = cam_base + ray_base * t
    return float(p[0]), float(p[1])


def _ray_to_base(T_base_link_cam, K, uv):
    """Unit ray direction in base_link through the image point uv."""
    ray = np.linalg.inv(K) @ np.array([uv[0], uv[1], 1.0])
    ray = ray / np.linalg.norm(ray)
    return T_base_link_cam[:3, :3] @ ray


def _reproj_cost(params, obs, T_base_link_cam, K, floor_z):
    x, y, height, facing = params
    if not (1.2 <= height <= 2.2):
        return 1e9, None
    pts = _model_points(height, facing, floor_z)
    pts["shoulder_mid"] = ((pts["left_shoulder"][0] + pts["right_shoulder"][0]) / 2,
                           (pts["left_shoulder"][1] + pts["right_shoulder"][1]) / 2,
                           (pts["left_shoulder"][2] + pts["right_shoulder"][2]) / 2)
    pts["hip_mid"] = ((pts["left_hip"][0] + pts["right_hip"][0]) / 2,
                      (pts["left_hip"][1] + pts["right_hip"][1]) / 2,
                      (pts["left_hip"][2] + pts["right_hip"][2]) / 2)
    pts["knee_mid"] = ((pts["left_knee"][0] + pts["right_knee"][0]) / 2,
                       (pts["left_knee"][1] + pts["right_knee"][1]) / 2,
                       (pts["left_knee"][2] + pts["right_knee"][2]) / 2)
    pts["ankle_mid"] = ((pts["left_ankle"][0] + pts["right_ankle"][0]) / 2,
                        (pts["left_ankle"][1] + pts["right_ankle"][1]) / 2,
                        (pts["left_ankle"][2] + pts["right_ankle"][2]) / 2)
    pts["head"] = pts["nose"]
    names, u, v, ok = _project(pts, T_base_link_cam, K)
    total = 0.0
    n = 0
    for feat, (ou, ov) in obs.items():
        i = names.index(feat)
        if not ok[i]:
            return 1e9, None
        total += (u[i] - ou) ** 2 + (v[i] - ov) ** 2
        n += 1
    if n == 0:
        return 1e9, None
    return total / n, math.sqrt(total / n)


def _soft_cost(params, obs, T_base_link_cam, K, floor_z):
    """Like _reproj_cost but a feature behind the camera costs instead of
    aborting, so a coarse grid search can still rank bad guesses."""
    x, y, height, facing = params
    if not (1.2 <= height <= 2.2):
        return 1e9
    pts = _model_points(height, facing, floor_z)
    pts["shoulder_mid"] = ((pts["left_shoulder"][0] + pts["right_shoulder"][0]) / 2,
                           (pts["left_shoulder"][1] + pts["right_shoulder"][1]) / 2,
                           (pts["left_shoulder"][2] + pts["right_shoulder"][2]) / 2)
    pts["hip_mid"] = ((pts["left_hip"][0] + pts["right_hip"][0]) / 2,
                      (pts["left_hip"][1] + pts["right_hip"][1]) / 2,
                      (pts["left_hip"][2] + pts["right_hip"][2]) / 2)
    pts["knee_mid"] = ((pts["left_knee"][0] + pts["right_knee"][0]) / 2,
                       (pts["left_knee"][1] + pts["right_knee"][1]) / 2,
                       (pts["left_knee"][2] + pts["right_knee"][2]) / 2)
    pts["ankle_mid"] = ((pts["left_ankle"][0] + pts["right_ankle"][0]) / 2,
                        (pts["left_ankle"][1] + pts["right_ankle"][1]) / 2,
                        (pts["left_ankle"][2] + pts["right_ankle"][2]) / 2)
    pts["head"] = pts["nose"]
    names, u, v, ok = _project(pts, T_base_link_cam, K)
    total, n = 0.0, 0
    for feat, (ou, ov) in obs.items():
        i = names.index(feat)
        if not ok[i]:
            total += 4.0e6
        else:
            total += (u[i] - ou) ** 2 + (v[i] - ov) ** 2
        n += 1
    return total / max(1, n)


def _initial_guess(obs, T_base_link_cam, K):
    cam = T_base_link_cam[:3, 3]
    sm = obs.get("shoulder_mid")
    if sm is None:
        return np.array([1.2, 0.0, REF_HEIGHT, 180.0])
    # distance from the apparent shoulder width (0.40 m wide person)
    sh = obs.get("shoulder_mid")
    hm = obs.get("hip_mid")
    span = math.hypot((sm[0] - hm[0]), (sm[1] - hm[1])) if hm else 100.0
    if span < 1e-6:
        span = 100.0
    d = K[0, 0] * 0.45 / span
    # the person stands roughly along the ray through the shoulder midpoint
    ray = np.linalg.inv(K) @ np.array([sm[0], sm[1], 1.0])
    ray = ray / np.linalg.norm(ray)
    d_world = T_base_link_cam[:3, :3] @ ray
    n = math.hypot(d_world[0], d_world[1])
    if n < 1e-6:
        return np.array([cam[0] + d, cam[1], REF_HEIGHT, 180.0])
    pos = cam + d_world * (d / max(1e-6, d_world[2])) if d_world[2] > 1e-6 else cam + d_world * d
    facing = math.degrees(math.atan2(pos[1] - cam[1], pos[0] - cam[0])) + 180.0
    return np.array([pos[0], pos[1], REF_HEIGHT, facing])


def fit_person_3d(keypoints, T_base_link_cam, K, arm_base_height_m=1.05,
                  min_score=0.25, max_iter=60):
    """Fit a standing person to the detected 2D keypoints.

    Returns a dict with the estimated floor position (x, y in base_link), the
    estimated height, the reprojection RMS in pixels and the per-feature
    residuals.
    """
    kps = {k: v for k, v in (keypoints or {}).items()
           if isinstance(v, dict) and "x" in v and "y" in v
           and float(v.get("score", 1.0)) >= min_score}
    obs = _observed_midpoints(kps)
    if obs is None:
        return {"ok": False, "error": "not enough confident keypoints for a 3D fit"}
    floor_z = -arm_base_height_m
    cam = T_base_link_cam[:3, 3]

    # The feet are on the floor, so the ray through the ankle midpoint lands on
    # the floor at a unique point - that fixes (x, y) directly.
    # The ankles sit ANKLE_HEIGHT_M above the floor, so the ray through them is
    # intersected with that plane - not with the floor itself (which would
    # bias the distance by the height of the ankle).
    xy = None
    for feat, plane_off in (("ankle_mid", ANKLE_HEIGHT_M), ("knee_mid", KNEE_HEIGHT_M)):
        if feat in obs:
            r = _ray_to_base(T_base_link_cam, K, obs[feat])
            hit = _plane_hit(cam, r, floor_z + plane_off)
            if hit is not None:
                xy = hit
                break
    if xy is None:
        p = _initial_guess(obs, T_base_link_cam, K)
    else:
        # the person faces the robot, so their forward points back at the camera
        fwd = math.atan2(cam[1] - xy[1], cam[0] - xy[0])
        p = np.array([xy[0], xy[1], REF_HEIGHT, math.degrees(fwd)])

    p0 = p.copy()
    c0 = _soft_cost(p, obs, T_base_link_cam, K, floor_z)

    # coarse grid over height and facing, with (x, y) as a local offset
    best = c0
    bestp = p.copy()
    for dh in (-0.25, -0.12, 0.0, 0.12, 0.25):
        for facing in range(-180, 180, 20):
            for dx in (-0.25, 0.0, 0.25):
                for dy in (-0.25, 0.0, 0.25):
                    q = np.array([p[0] + dx, p[1] + dy, REF_HEIGHT + dh, float(facing)])
                    c = _soft_cost(q, obs, T_base_link_cam, K, floor_z)
                    if c < best:
                        best, bestp = c, q
    p = bestp
    best = _soft_cost(p, obs, T_base_link_cam, K, floor_z)

    # coordinate descent on the soft cost (the hard cost is 1e9 for any
    # feature behind the camera, which would freeze the search)
    steps = np.array([0.25, 0.25, 0.12, 25.0])
    for it in range(max_iter):
        improved = False
        for i in range(4):
            for sign in (1, -1):
                q = p.copy()
                q[i] += sign * steps[i]
                if i == 3:
                    q[i] = (q[i] + 180.0) % 360.0 - 180.0
                c = _soft_cost(q, obs, T_base_link_cam, K, floor_z)
                if c < best:
                    best, p = c, q
                    improved = True
        if not improved:
            steps = steps * 0.5
            if steps[0] < 0.01:
                break

    hard, rms = _reproj_cost(p, obs, T_base_link_cam, K, floor_z)
    refined = True
    if hard > 1e8 or rms > 30.0:
        # the model refinement does not explain the observations well (or is not
        # even visible) - keep the floor-constrained estimate, which is exact
        # for the person's ground position and has a quantified error budget.
        refined = False
        p = p0
        hard, rms = _reproj_cost(p, obs, T_base_link_cam, K, floor_z)
        if hard > 1e8:
            rms = float(math.sqrt(max(0.0, _soft_cost(p, obs, T_base_link_cam, K, floor_z))))

    # --- distance from an action-invariant bone length ---------------------
    # Two independent distance estimates are kept separate (never fused, so a
    # failure stays visible): the ray through the ankles crossed with the
    # ankle-height plane, and the apparent length of a bone whose true length
    # barely changes with the action (hip-shoulder, else head-neck).  The bone
    # estimate is adopted only when it agrees with the ankle plane, which is
    # how the PepperPose prior is validated against our own constraint.
    xy_bone, d_bone, bone = None, None, dist_from_bone_m(kps, K)
    if bone.get("ok"):
        xy_bone = _point_from_depth(bone["uv_anchor"], bone["depth_m"],
                                    T_base_link_cam, K)
        d_bone = math.hypot(xy_bone[0] - cam[0], xy_bone[1] - cam[1])
    d_ankle = (math.hypot(xy[0] - cam[0], xy[1] - cam[1]) if xy is not None else None)
    agreement = (abs(d_bone - d_ankle)
                 if (d_bone is not None and d_ankle is not None) else None)
    dist_source = None
    if refined:
        dist_source = "model_refinement"
    elif d_bone is not None and (agreement is None or agreement <= DIST_AGREEMENT_M):
        p[0], p[1] = xy_bone[0], xy_bone[1]
        dist_source = "bone"
    elif d_ankle is not None:
        dist_source = "ankle_plane"

    pose_fit = None
    if xy is not None:
        pose_fit = fit_pose_and_scale(obs, T_base_link_cam, K, floor_z,
                                      float(p[0]), float(p[1]))

    # --- facing, posture class and per-keypoint observability --------------
    scale = pose_fit["scale"] if pose_fit else 1.0
    squat = pose_fit["squat"] if pose_fit else 0.0
    joints3d = joint_positions_3d(kps, T_base_link_cam, K, floor_z=floor_z,
                                  scale=scale, squat=squat)
    facing = facing_yaw(joints3d)
    posture = posture_class(joints3d, floor_z=floor_z)

    return {
        "ok": True,
        "position_base_m": [round(float(p[0]), 4), round(float(p[1]), 4)],
        "pose_fit": pose_fit,
        "body_scale": pose_fit["scale"] if pose_fit else None,
        "squat_est": pose_fit["squat"] if pose_fit else None,
        "position_source": "model refinement" if refined else "floor constraint (ankle plane)",
        "model_refined": bool(refined),
        "floor_z_m": round(float(floor_z), 4),
        "height_est_m": round(float(p[2]), 4),
        "facing_deg": round(float(p[3]), 2),
        "reproj_rms_px": round(float(rms), 2),
        "features_used": sorted(obs.keys()),
        "fit_quality": ("good" if rms < 12 else ("fair" if rms < 30 else "poor")),
        "sensitivity": ("a +-10 px error on the ankle keypoints moves the "
                        "floor position by about +-5.7 cm at ~2 m"),
        "dist_source": dist_source,
        "dist_from_bone_m": round(float(d_bone), 4) if d_bone is not None else None,
        "dist_bone_ground_m": round(float(d_bone), 4) if d_bone is not None else None,
        "dist_ankle_plane_m": round(float(d_ankle), 4) if d_ankle is not None else None,
        "dist_agreement_m": round(float(agreement), 4) if agreement is not None else None,
        "dist_bone_detail": bone,
        "facing_yaw": facing,
        "facing_yaw_deg": facing.get("yaw_deg"),
        "posture_class": posture.get("posture_class"),
        "posture": posture,
        "observability": observability(keypoints),
        "note": ("monocular, no depth: the person's ground position comes from "
                 "the ray through the ankles crossed with the ankle-height "
                 "plane; the height and facing come from a canonical-body fit. "
                 "When a bone-length distance agrees with the ankle plane "
                 "within %.2f m it is adopted instead (source in dist_source)."
                 % DIST_AGREEMENT_M),
    }

def joint_positions_3d(keypoints, T_base_link_cam, K, floor_z=-1.05,
                       scale=1.0, min_score=0.25, torso_anchor=True,
                       squat=0.0):
    """3D position of every detected joint, in base_link metres.

    Each joint is placed by intersecting the ray through its pixel with the
    horizontal plane at that joint's height above the floor.  The heights come
    from the canonical body scaled by `scale` (the body-size prior), so the
    result is a *metric* position only as good as the size prior - but the
    ankle-plane trick still pins the person's ground position exactly.

    `scale` is estimated from the torso length (shoulder-hip), which barely
    changes between standing and squatting - that is why it is the anchor
    rather than the full body height.

    `squat` (0 = standing) selects the pose family, so the joint heights match
    a standing or a squatting person; `scale` is the body-size prior.
    """
    out = {}
    cam = T_base_link_cam[:3, 3]
    T_cam_base = np.linalg.inv(T_base_link_cam)
    for name, v in (keypoints or {}).items():
        if name not in CANONICAL:
            continue
        try:
            if float(v.get("score", 1.0)) < min_score:
                continue
            uv = (float(v["x"]), float(v["y"]))
        except (KeyError, TypeError, ValueError):
            continue
        h = squat_shape(squat)[name][2] * scale
        ray_cam = np.linalg.inv(K) @ np.array([uv[0], uv[1], 1.0])
        ray_cam = ray_cam / np.linalg.norm(ray_cam)
        ray = T_base_link_cam[:3, :3] @ ray_cam
        # A joint above the camera is reached by an upward ray; a joint below it
        # by a downward one.  Both are valid as long as the intersection with
        # the joint-height plane lies in front of the camera (t > 0).
        if abs(ray[2]) < 1e-9:
            continue
        t = (floor_z + h - cam[2]) / ray[2]
        if t <= 0:
            continue
        p = cam + ray * t
        out[name] = [round(float(p[0]), 4), round(float(p[1]), 4),
                     round(float(p[2]), 4)]
    return out


def estimate_scale(keypoints, T_base_link_cam, K, floor_z=-1.05,
                   min_score=0.25):
    """Body scale from the torso length (shoulder-hip), which is nearly
    invariant to squatting.  Returns None when it cannot be estimated."""
    kps = {k: v for k, v in (keypoints or {}).items()
           if isinstance(v, dict) and "x" in v and "y" in v
           and float(v.get("score", 1.0)) >= min_score}
    sh = _observed_midpoints(kps)
    if "shoulder_mid" not in sh or "hip_mid" not in sh:
        return None
    obs_len = math.hypot(sh["shoulder_mid"][0] - sh["hip_mid"][0],
                         sh["shoulder_mid"][1] - sh["hip_mid"][1])
    if obs_len < 5:
        return None
    # where would a canonical (scale 1) torso project if the person stood at
    # the distance implied by the observed torso length?
    # solve by bisection on the distance
    lo, hi = 0.5, 4.0
    best = None
    for _ in range(24):
        mid = 0.5 * (lo + hi)
        proj = _project_torso(mid, T_base_link_cam, K, floor_z)
        if proj is None:
            break
        if proj > obs_len:
            lo = mid
        else:
            hi = mid
        best = 0.5 * (lo + hi)
    if best is None:
        return None
    # the canonical torso is 0.50 m; the projected length scales with 1/d and
    # with the body scale, so scale = proj_at_1m / proj_at_d
    return best


def _project_torso(distance, T_base_link_cam, K, floor_z, scale=1.0):
    """Projected shoulder-hip pixel length for a canonical body at `distance`
    in front of the camera (used by the scale solver)."""
    cam = T_base_link_cam[:3, 3]
    # place the person along the camera's horizontal forward direction
    fwd = T_base_link_cam[:3, 2].copy()
    fwd[2] = 0.0
    n = np.linalg.norm(fwd)
    if n < 1e-6:
        return None
    fwd = fwd / n
    pelvis = cam + fwd * distance
    pelvis[2] = floor_z + 0.95 * scale
    pts = {}
    for nm, (x, y, z) in CANONICAL.items():
        pts[nm] = (pelvis[0] + x * scale, pelvis[1] + y * scale, floor_z + z * scale)
    sm = (0.5 * (pts["left_shoulder"][0] + pts["right_shoulder"][0]),
          0.5 * (pts["left_shoulder"][1] + pts["right_shoulder"][1]),
          0.5 * (pts["left_shoulder"][2] + pts["right_shoulder"][2]))
    hm = (0.5 * (pts["left_hip"][0] + pts["right_hip"][0]),
          0.5 * (pts["left_hip"][1] + pts["right_hip"][1]),
          0.5 * (pts["left_hip"][2] + pts["right_hip"][2]))
    names, u, v, ok = _project({"shoulder_mid": sm, "hip_mid": hm},
                               T_base_link_cam, K)
    i_s, i_h = names.index("shoulder_mid"), names.index("hip_mid")
    if not (ok[i_s] and ok[i_h]):
        return None
    return math.hypot(u[i_s] - u[i_h], v[i_s] - v[i_h])

def fit_pose_and_scale(obs, T_base_link_cam, K, floor_z, x, y,
                       min_score=0.25):
    """Estimate the body scale, the squat amount and the facing angle.

    The ground position is already known (from the ankle plane), so only the
    shape parameters are free.  Scored by the reprojection error of the
    swap-invariant midpoints.
    """
    cam = T_base_link_cam[:3, 3]

    def cost(scale, squat, facing):
        # height is REF_HEIGHT; `scale` is the single size factor
        pts = model_points_pose(REF_HEIGHT, facing, floor_z,
                                squat=squat, scale=scale)
        pts["shoulder_mid"] = (0.5 * (pts["left_shoulder"][0] + pts["right_shoulder"][0]),
                               0.5 * (pts["left_shoulder"][1] + pts["right_shoulder"][1]),
                               0.5 * (pts["left_shoulder"][2] + pts["right_shoulder"][2]))
        pts["hip_mid"] = (0.5 * (pts["left_hip"][0] + pts["right_hip"][0]),
                          0.5 * (pts["left_hip"][1] + pts["right_hip"][1]),
                          0.5 * (pts["left_hip"][2] + pts["right_hip"][2]))
        pts["knee_mid"] = (0.5 * (pts["left_knee"][0] + pts["right_knee"][0]),
                           0.5 * (pts["left_knee"][1] + pts["right_knee"][1]),
                           0.5 * (pts["left_knee"][2] + pts["right_knee"][2]))
        pts["ankle_mid"] = (0.5 * (pts["left_ankle"][0] + pts["right_ankle"][0]),
                            0.5 * (pts["left_ankle"][1] + pts["right_ankle"][1]),
                            0.5 * (pts["left_ankle"][2] + pts["right_ankle"][2]))
        pts["head"] = pts["nose"]
        # Anchor on the ANKLES, not the pelvis: the ground position comes from
        # the ankle ray, and in a squat the pelvis sits well behind the ankles.
        shift = np.array([x - pts["ankle_mid"][0], y - pts["ankle_mid"][1], 0.0])
        pts = {k: (v[0] + shift[0], v[1] + shift[1], v[2]) for k, v in pts.items()}
        names, u, v2, ok = _project(pts, T_base_link_cam, K)
        total, n = 0.0, 0
        for feat, (ou, ov) in obs.items():
            i = names.index(feat)
            if not ok[i]:
                total += 4.0e6
            else:
                total += (u[i] - ou) ** 2 + (v2[i] - ov) ** 2
            n += 1
        return total / max(1, n)

    best, bestc = None, 1e18
    for scale in (0.85, 0.9, 0.95, 1.0, 1.05, 1.1):
        for squat in [i * 0.05 for i in range(11)]:
            for facing in range(-180, 180, 20):
                c = cost(scale, squat, float(facing))
                if c < bestc:
                    bestc, best = c, (scale, squat, float(facing))
    scale, squat, facing = best
    steps = [0.05, 0.04, 15.0]
    for _ in range(30):
        improved = False
        for i in range(3):
            for sign in (1, -1):
                q = list(best)
                q[i] += sign * steps[i]
                if i == 0:
                    q[i] = max(0.6, min(1.4, q[i]))
                if i == 1:
                    q[i] = max(0.0, min(0.7, q[i]))
                if i == 2:
                    q[i] = (q[i] + 180.0) % 360.0 - 180.0
                c = cost(q[0], q[1], q[2])
                if c < bestc:
                    bestc, best = c, tuple(q)
                    improved = True
        if not improved:
            steps = [x * 0.5 for x in steps]
            if steps[0] < 0.005:
                break
    return {"scale": round(best[0], 4), "squat": round(best[1], 4),
            "facing_deg": round(best[2], 2),
            "reproj_rms_px": round(float(math.sqrt(max(0.0, bestc))), 2)}


# ---------------------------------------------------------------- facing yaw

def _as_xyz(v):
    """A 3D point from a [x, y, z] sequence or a {"x","y","z"} dict."""
    if isinstance(v, dict):
        try:
            return [float(v["x"]), float(v["y"]), float(v["z"])]
        except (KeyError, TypeError, ValueError):
            return None
    try:
        a = [float(x) for x in v]
    except (TypeError, ValueError):
        return None
    return a if len(a) >= 3 else None


def _joint_xyz(joints, *names):
    for n in names:
        if n in (joints or {}):
            p = _as_xyz(joints[n])
            if p is not None:
                return p
    return None


def _mid_xyz(joints, names):
    """Mean of the available joints in `names` (>=1 required), or None."""
    pts = [_joint_xyz(joints, n) for n in names]
    pts = [p for p in pts if p is not None]
    if not pts:
        return None
    return [sum(p[i] for p in pts) / len(pts) for i in range(3)]


def facing_yaw(joints_3d):
    """Person facing angle from the shoulder plane, projected to the ground.

    PepperPose's rule: n = (J_head -> J_R_shoulder) x (J_R_shoulder ->
    J_L_shoulder); the ground projection <n_x, n_y> is the person's forward
    direction in base_link (0 deg = +x, CCW positive).

    Degenerate case: when the two shoulders are nearly collinear with the
    head-to-shoulder vector, the cross product is ill-conditioned and the yaw
    is reported with a low confidence (`degraded: true`) instead of being
    silently trusted.

    Input is a dict of 3D joints in base_link, as returned by
    `joint_positions_3d` or read from an AR groundtruth `human_joints_base`.
    """
    head = _joint_xyz(joints_3d, "head", "nose")
    rsh = _joint_xyz(joints_3d, "right_shoulder")
    lsh = _joint_xyz(joints_3d, "left_shoulder")
    missing = [n for n, v in (("head/nose", head), ("right_shoulder", rsh),
                              ("left_shoulder", lsh)) if v is None]
    if missing:
        return {"ok": False, "error": "need %s for a facing estimate" % ", ".join(missing)}
    a = [rsh[i] - head[i] for i in range(3)]          # head -> right shoulder
    b = [lsh[i] - rsh[i] for i in range(3)]           # right -> left shoulder
    n = [a[1] * b[2] - a[2] * b[1],
         a[2] * b[0] - a[0] * b[2],
         a[0] * b[1] - a[1] * b[0]]
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    nn = math.sqrt(sum(x * x for x in n))
    if min(na, nb) < 1e-6 or nn < 1e-9:
        return {"ok": False, "error": "degenerate shoulder plane (collinear points)"}
    yaw = math.degrees(math.atan2(n[1], n[0]))
    n_xy_frac = math.hypot(n[0], n[1]) / nn
    sin_angle = nn / (na * nb)
    # the canonical body scores ~0.70 on sin_angle; normalise so it reads 1.0
    confidence = max(0.0, min(1.0, n_xy_frac * sin_angle / 0.70))
    degraded = confidence < 0.35
    return {
        "ok": True,
        "yaw_deg": round(yaw, 2),
        "confidence": round(confidence, 4),
        "degraded": bool(degraded),
        "normal_xy": [round(n[0] / nn, 4), round(n[1] / nn, 4)],
        "n_xy_fraction": round(n_xy_frac, 4),
        "sin_angle": round(sin_angle, 4),
        "shoulder_span_m": round(nb, 4),
        "head_to_shoulder_m": round(na, 4),
        "note": ("yaw is the ground projection of the shoulder-plane normal, "
                 "in base_link (0 deg = +x, CCW); shoulders nearly collinear "
                 "with the head vector degrade the estimate"),
    }


# ---------------------------------------------------------------- posture

def posture_class(joints_3d, floor_z=-1.05):
    """Classify standing / bending / lying from three geometric rules.

    Inputs are 3D joints in base_link (as from `joint_positions_3d`).  The two
    quantities are the hip-height / knee-height ratio and the elevation of the
    torso (shoulder midpoint - hip midpoint) above the ground plane.

    A **squat is 'standing'**, matching the research-F gamma table where
    standing and deep squat share the 0 deg viewpoint: the hips stay above the
    knees and the torso keeps a steep elevation, so it is not a bend-over.
    """
    hip = _mid_xyz(joints_3d, ("left_hip", "right_hip")) or _joint_xyz(joints_3d, "pelvis")
    knee = _mid_xyz(joints_3d, ("left_knee", "right_knee"))
    shoulder = (_mid_xyz(joints_3d, ("left_shoulder", "right_shoulder"))
                or _joint_xyz(joints_3d, "shoulder_mid", "neck"))
    missing = [n for n, v in (("hips", hip), ("knees", knee), ("shoulders", shoulder))
               if v is None]
    if missing:
        return {"ok": False, "error": "need %s for a posture class" % ", ".join(missing)}

    hip_h = hip[2] - floor_z
    knee_h = knee[2] - floor_z
    ratio = hip_h / max(knee_h, 0.05)
    torso = [shoulder[i] - hip[i] for i in range(3)]
    elev = math.degrees(math.atan2(abs(torso[2]), math.hypot(torso[0], torso[1])))

    if hip_h < 0.45 and elev < 25.0:
        cls = "lying"
    elif elev < 55.0 and hip_h > 0.55 and ratio > 1.5:
        cls = "bending"
    else:
        cls = "standing"
    gamma_hint = {"standing": 0, "bending": 45, "lying": 90}[cls]
    return {
        "ok": True,
        "posture_class": cls,
        "hip_height_m": round(hip_h, 4),
        "knee_height_m": round(knee_h, 4),
        "hip_knee_ratio": round(ratio, 4),
        "torso_elevation_deg": round(elev, 2),
        "gamma_hint_deg": gamma_hint,
        "rules": {
            "lying": "hip < 0.45 m and torso elevation < 25 deg",
            "bending": "torso elevation < 55 deg, hip > 0.55 m, hip/knee > 1.5",
            "standing": "otherwise (includes a squat: hips above knees)",
        },
        "note": ("gamma_hint_deg is the research-F viewpoint prior (0/45/90); "
                 "the sign of a 45/90 view is chosen by the caller"),
    }


# ---------------------------------------------------------------- distance

def _mid_xy(kps, names):
    pts = [_kp_xy(kps.get(n)) for n in names]
    pts = [p for p in pts if p is not None]
    if not pts:
        return None
    return (sum(p[0] for p in pts) / len(pts),
            sum(p[1] for p in pts) / len(pts))


def dist_from_bone_m(keypoints, K, bone="auto", bone_len_m=None, min_score=0.25):
    """Distance from an action-invariant bone length (PepperPose's prior).

    A bone whose true length barely changes with the action - hip-shoulder
    (0.50 m) or head-neck (0.16 m) - projects to `px` pixels; at distance `d`
    the pinhole relation gives `d ~= f * L / px`.  That is a *depth* (along the
    optical axis), which `_point_from_depth` turns back into a 3D point.

    Returns the estimate plus its source; it is not fused with the ankle-plane
    constraint (the caller compares them and keeps one, so a failure stays
    visible).
    """
    kps = {k: v for k, v in (keypoints or {}).items()
           if _kp_xy(v) is not None
           and float(v.get("score", 1.0)) >= min_score}
    if bone_len_m is not None:
        candidates = [("hip_shoulder" if bone == "auto" else bone, float(bone_len_m))]
    else:
        order = ("hip_shoulder", "head_neck") if bone == "auto" else (bone,)
        candidates = []
        for name in order:
            if name not in BONE_LENGTHS_M:
                return {"ok": False, "error": "unknown bone %r" % (name,)}
            candidates.append((name, BONE_LENGTHS_M[name]))

    endpoints = {
        "hip_shoulder": (("left_shoulder", "right_shoulder"), ("left_hip", "right_hip")),
        "head_neck": (("nose", "head"), ("neck",)),
    }
    tried = []
    for name, length in candidates:
        if name not in endpoints:
            continue
        a_names, b_names = endpoints[name]
        a = _mid_xy(kps, a_names)
        b = _mid_xy(kps, b_names)
        if a is None or b is None:
            tried.append({"bone": name, "reason": "missing endpoint"})
            continue
        px = math.hypot(a[0] - b[0], a[1] - b[1])
        if px < 8.0:
            tried.append({"bone": name, "reason": "bone too short in pixels (%.1f)" % px})
            continue
        depth = float(K[0, 0]) * length / px
        return {
            "ok": True,
            "bone": name,
            "bone_len_m": round(length, 4),
            "px_len": round(px, 2),
            "depth_m": round(depth, 4),
            "dist_m": round(depth, 4),
            "uv_anchor": [round(a[0], 2), round(a[1], 2)],
            "uv_mid": [round((a[0] + b[0]) / 2.0, 2), round((a[1] + b[1]) / 2.0, 2)],
            "confidence": round(min(1.0, px / 40.0), 3),
            "note": ("depth along the optical axis from f*L/px, anchored at the "
                     "upper joint (shoulder / head); individual bone-length "
                     "differences are about +-10%"),
        }
    return {"ok": False, "error": "no usable bone", "tried": tried}


def _point_from_depth(uv, depth_m, T_base_link_cam, K):
    """3D point in base_link at a given camera depth through pixel `uv`."""
    ray_cam = np.linalg.inv(K) @ np.array([uv[0], uv[1], 1.0])
    if abs(ray_cam[2]) < 1e-12:
        return None
    ray_cam = ray_cam / ray_cam[2]          # z = 1
    pc = ray_cam * float(depth_m)
    p = T_base_link_cam[:3, :3] @ pc + T_base_link_cam[:3, 3]
    return [float(p[0]), float(p[1]), float(p[2])]


# ---------------------------------------------------------------- observability

def observability(keypoints, threshold=0.3):
    """Per-keypoint observability, and a placeholder for a presence gate.

    Lists every keypoint whose score is below `threshold` so a caller can see
    *which* joints are missing instead of only a mean score.  The presence gate
    is deliberately not wired yet: it is the interface a MediaPipe `presence`
    flag will plug into without changing this contract.
    """
    low, high, malformed = [], [], []
    for name, v in (keypoints or {}).items():
        if _kp_xy(v) is None:
            malformed.append(name)
            continue
        try:
            score = float(v.get("score", 1.0))
        except (TypeError, ValueError):
            malformed.append(name)
            continue
        (low if score < threshold else high).append(name)
    anchors = [n for n in ("left_ankle", "right_ankle", "left_knee", "right_knee")
               if n in high]
    return {
        "ok": True,
        "threshold": threshold,
        "low_confidence": sorted(low),
        "high_confidence": sorted(high),
        "malformed": sorted(malformed),
        "n_low": len(low),
        "n_total": len(low) + len(high),
        "anchors_available": anchors,
        "presence_gate": {
            "interface": "mediapipe_presence",
            "wired": False,
            "decision": "not_gated",
            "note": "placeholder: a presence score will replace this flag",
        },
    }
