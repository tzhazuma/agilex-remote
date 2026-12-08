#!/usr/bin/env python3
"""Pure-NumPy geometry for the human-pointing task (arm base_link frame).

Everything here is *offline*: no robot SDK, no CAN, no HTTP, no lease.
The outputs are joint angles and safety numbers; nothing here executes a
move.  The skill layer above decides what (if anything) to do with them.

Why joint-space search instead of the onboard IK
--------------------------------------------------
`piper_kinematics.ik()` weights orientation at 0.2 relative to position and
requires a rotation residual <= 1e-3 rad (~0.057 deg).  Measured on this
robot that combination never converges for a *pointing* pose: the position
resolves to 0.0 mm while the pointing error stays at 50-100 deg.  The Piper's
fingertip lies along its forearm, so pointing accurately requires the
"arm extended and aimed" branch - exactly the one position-first IK drops.

So we search joint space directly (uniform sampling + local refinement) and
score by the *measured* outcome (FK -> fingertip -> pointing error), not by
an IK residual.

Frame conventions
-----------------
* `base_link` is the arm's own base (at the shoulder).  `base_link -> link6`
  comes from the URDF; `link6 -> camera` from the hand-eye calibration.
* Z is up in base_link.  The floor is `base_link.z = -arm_base_height_m`
  (a declared assumption, not a measurement).
* The arm's mounting pose inside the robot chassis is NOT known; every
  number here is therefore "in the arm's base_link frame".
"""
import json
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
KIN_DIR = os.path.join(HERE, "assets", "kinematics")
HAND_EYE_DIR = os.path.join(HERE, "assets", "handeye")
GEO = os.path.join(HERE, "geometry.json")

# --- declared assumptions (never silently changed) -------------------------
ARM_BASE_HEIGHT_M = 1.05        # arm base_link height above the floor
BUBBLE_RADIUS_M = 0.60          # keep the fingertip outside this radius of the body axis
MIN_CLEARANCE_M = 0.15          # fingertip -> body surface
FINGER_LEN_M = 0.1358           # link6 -> fingertip along the tool axis
TOOL_AXIS_LOCAL = (0.0, -1.0, 0.0)   # link6 local -Y is the tool axis (Piper)

DEFAULTS = {
    "bubble_radius_m": BUBBLE_RADIUS_M,
    "min_clearance_m": MIN_CLEARANCE_M,
    "finger_len_m": FINGER_LEN_M,
    "arm_base_height_m": ARM_BASE_HEIGHT_M,
    "reach_tolerance_m": 0.05,
    "orientation_tolerance_rad": 0.18,   # ~10.3 deg
    "n_samples": 60000,
    "refine_rounds": 3,
    "seed": 20261207,
}


def _geometry():
    with open(GEO, encoding="utf-8") as f:
        return json.load(f)


class ArmGeometry:
    """FK + hand-eye + camera intrinsics for one arm."""

    def __init__(self, arm: str):
        import sys
        if KIN_DIR not in sys.path:
            sys.path.insert(0, KIN_DIR)
        from piper_kinematics import PiperKinematics, Rejected  # noqa: F401
        self.arm = arm
        kin_path = os.path.join(KIN_DIR, "piper_description.urdf")
        self.kin = PiperKinematics(kin_path)
        he_file = ("right_handeye_solution.json" if arm == "right" else "handeye_solution.json")
        he_path = os.path.join(HAND_EYE_DIR, he_file)
        if not os.path.exists(he_path):
            # sibling work package layout (dev checkout)
            he_path = os.path.join(os.path.dirname(HERE), "..", "realtest-20261129", he_file)
        with open(he_path, encoding="utf-8") as f:
            he = json.load(f)
        self.handeye = he
        self.T_link6_cam = np.asarray(he["camera_to_link6"], dtype=float)
        geo = _geometry()
        cam_key = "0" if arm == "right" else "2"
        self.K = np.asarray(geo["cameras"][cam_key]["K"], dtype=float)
        self.dist = np.asarray(geo["cameras"][cam_key]["dist"], dtype=float)

    # --- frames -----------------------------------------------------------
    def camera_pose(self, q):
        """T_base_link<-cam for joint vector q (rad)."""
        T6 = self.kin.fk(q)
        T = T6 @ self.T_link6_cam
        return T

    def batch_fk(self, Q):
        """Vectorised FK -> (N,4,4) link6 poses in base_link."""
        N = Q.shape[0]
        T = np.tile(np.eye(4), (N, 1, 1))
        for k, j in enumerate(self.kin.joints):
            T = T @ j["origin"]
            ang = Q[:, k]
            axis = j["axis"]
            Kx = np.array([[0, -axis[2], axis[1]], [axis[2], 0, -axis[0]], [-axis[1], axis[0], 0]])
            R = (np.eye(3)[None] + np.sin(ang)[:, None, None] * Kx[None]
                 + (1 - np.cos(ang))[:, None, None] * (Kx @ Kx)[None])
            T[:, :3, :3] = T[:, :3, :3] @ R
        return T

    def camera_roll_deg(self, q):
        """Image roll of the wrist camera, in degrees.

        The camera frame is x-right / y-down / z-forward.  The world up in the
        arm's base_link frame is +z.  The roll is the angle of that up vector
        inside the image plane - a property of the camera, independent of the
        person, so it can be computed exactly from the arm pose.
        """
        T = self.camera_pose(q)
        R = T[:3, :3]
        up = np.array([0.0, 0.0, 1.0])
        right = float(up @ R[:, 0])          # world up, along image right
        down = float(up @ R[:, 1])           # world up, along image down
        # content rotation that would bring the world up back to image-up (0,-1)
        return float(np.degrees(np.arctan2(right, -down)))

    def fingertips(self, link6_T, finger_len_m):
        """Fingertip positions for batched link6 poses -> (N,3), (N,3) tool axis."""
        R = link6_T[:, :3, :3]
        t = link6_T[:, :3, 3]
        tool = np.einsum("nij,j->ni", R, np.asarray(TOOL_AXIS_LOCAL, dtype=float))
        tip = t + tool * finger_len_m
        return tip, tool

    def project(self, pts_cam):
        z = pts_cam[:, 2]
        ok = z > 1e-6
        x = np.full(len(z), np.nan)
        y = np.full(len(z), np.nan)
        x[ok] = self.K[0, 0] * pts_cam[ok, 0] / z[ok] + self.K[0, 2]
        y[ok] = self.K[1, 1] * pts_cam[ok, 1] / z[ok] + self.K[1, 2]
        return np.stack([x, y], axis=1), z, ok


# ---------------------------------------------------------------- helpers

def _sample(arm: ArmGeometry, n, rng):
    # 不用 rng.uniform(array_low, array_high, size=(n,6))：数组边界广播写法在
    # 某些 numpy 版本上会崩。手工展开在 1.21 / 2.x 上行为一致。
    lo, hi = arm.kin.lower, arm.kin.upper
    return lo + rng.random((n, 6)) * (hi - lo)


def _refine(arm: ArmGeometry, q, n, rng, scale):
    span = (arm.kin.upper - arm.kin.lower) * scale
    return np.clip(q[None, :] + rng.normal(0, 1, size=(n, 6)) * span,
                   arm.kin.lower, arm.kin.upper)


def _vertical_axis_distance(p, axis_xy, axis_z_range):
    """Distance from p to the vertical body axis (a finite z segment)."""
    dx = p[0] - axis_xy[0]
    dy = p[1] - axis_xy[1]
    radial = float(np.hypot(dx, dy))
    if p[2] < axis_z_range[0]:
        return float(np.sqrt(radial ** 2 + (p[2] - axis_z_range[0]) ** 2))
    if p[2] > axis_z_range[1]:
        return float(np.sqrt(radial ** 2 + (p[2] - axis_z_range[1]) ** 2))
    return radial


# ---------------------------------------------------------------- survey

def solve_survey(arm: ArmGeometry, distance_m, azimuth_deg, cfg=None):
    """Find an arm pose whose *wrist camera* looks at a standing person.

    The wrist camera is the only camera present (the global BRIO / Intel
    RealSense are absent hardware), so parking the arm in a "survey" pose is
    how the robot gets a view of the person at all.

    Returns a dict with the joint angles plus the measured framing.
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    rng = np.random.default_rng(cfg["seed"])
    az = np.radians(azimuth_deg)
    R = np.array([[np.cos(az), -np.sin(az), 0.0],
                  [np.sin(az), np.cos(az), 0.0], [0.0, 0.0, 1.0]])
    base = np.array([distance_m, 0.0, -cfg["arm_base_height_m"]])
    human = _standing_joints()
    P = np.asarray([base + R @ np.asarray(v) for v in human.values()], dtype=float)
    names = list(human.keys())
    center = 0.5 * (P[names.index("pelvis")] + P[names.index("neck")])

    def evaluate(Q):
        T6 = arm.batch_fk(Q)
        blk = np.eye(4)
        blk[:3, :3] = arm.T_link6_cam[:3, :3]
        blk[:3, 3] = arm.T_link6_cam[:3, 3]
        camT = T6 @ blk
        camR = camT[:, :3, :3]
        camt = camT[:, :3, 3]
        cam_z = camR[:, :, 2]
        to = center[None, :] - camt
        d = np.linalg.norm(to, axis=1)
        dn = np.maximum(d, 1e-9)
        cos = np.clip(np.einsum("ni,ni->n", cam_z, to / dn[:, None]), -1, 1)
        ang = np.degrees(np.arccos(cos))
        cam_up_z = -camR[:, 2, 1]
        # project the human into the camera
        Rt = np.transpose(camR, (0, 2, 1))
        pc = np.einsum("nij,npj->npi", Rt, P[None, :, :] - camt[:, None, :])
        uv, z, ok = arm.project(pc.reshape(-1, 3))
        uv = uv.reshape(pc.shape[0], pc.shape[1], 2)
        ok = ok.reshape(pc.shape[0], pc.shape[1])
        margin = 30.0
        inside = ((uv[:, :, 0] > margin) & (uv[:, :, 0] < 640 - margin) &
                  (uv[:, :, 1] > margin) & (uv[:, :, 1] < 480 - margin)).all(axis=1)
        in_front = ok.all(axis=1)
        cam_h = camt[:, 2] + cfg["arm_base_height_m"]
        good = in_front & inside & (cam_h >= 0.90) & (cam_h <= 1.35) & \
               (d >= 0.70) & (d <= 1.60) & (cam_up_z > 0.55)
        return np.where(good, ang, 1e6), ang, camt, camR, d, cam_h, uv, good, cam_up_z

    best = None
    for rnd in range(cfg["refine_rounds"] + 1):
        if rnd == 0:
            Q = _sample(arm, cfg["n_samples"], rng)
        else:
            if best is None:
                break
            Q = _refine(arm, best["q"], max(20000, cfg["n_samples"] // 6), rng, 0.18 ** rnd)
        score, ang, camt, camR, d, cam_h, uv, good, up = evaluate(Q)
        i = int(np.argmin(score))
        cand = {"q": Q[i], "ang": float(ang[i]), "good": bool(good[i]),
                "camt": camt[i], "camR": camR[i], "d": float(d[i]),
                "cam_h": float(cam_h[i]), "uv": uv[i], "up": float(up[i])}
        if best is None or cand["ang"] < best["ang"]:
            best = cand
        if best["good"] and best["ang"] < 0.5:
            break

    T = np.eye(4)
    T[:3, :3] = best["camR"]
    T[:3, 3] = best["camt"]
    uvs = best["uv"]
    return {
        "ok": True,
        "arm": arm.arm,
        "feasible": bool(best["good"]),
        "joints_deg": [round(float(x), 2) for x in np.degrees(best["q"])],
        "pointing_axis_error_deg": round(best["ang"], 3),
        "camera_pos_base_m": [round(float(x), 4) for x in best["camt"]],
        "camera_height_m": round(best["cam_h"], 4),
        "camera_to_human_m": round(best["d"], 4),
        "image_upright_score": round(best["up"], 4),
        "T_base_link_cam": T.tolist(),
        "framing": {
            "joints_in_frame": {n: [round(float(uvs[i, 0]), 1), round(float(uvs[i, 1]), 1)]
                                for i, n in enumerate(names)},
            "note": "image is rolled 30-50 deg by design: the wrist camera is side-mounted",
        },
        "assumptions": {
            "arm_base_height_m": cfg["arm_base_height_m"],
            "frame": "arm base_link (chassis mounting pose NOT known)",
        },
    }


# ---------------------------------------------------------------- pointing

def solve_point(arm: ArmGeometry, target_xyz_base, human_center_xyz_base,
                body_radius_m=0.15, body_half_height_m=0.45, cfg=None):
    """Find an arm pose whose fingertip *points at* a 3D target on a person.

    The person is modelled as a vertical cylinder (radius ``body_radius_m``,
    half height ``body_half_height_m``) centred on ``human_center_xyz_base``;
    the fingertip must stay outside the safety bubble around that axis and
    keep a minimum clearance from the body surface.
    """
    cfg = dict(DEFAULTS, **(cfg or {}))
    rng = np.random.default_rng(cfg["seed"])
    target = np.asarray(target_xyz_base, dtype=float)
    center = np.asarray(human_center_xyz_base, dtype=float)
    axis_xy = center[:2]
    axis_z = (center[2] - body_half_height_m, center[2] + body_half_height_m)
    bubble = cfg["bubble_radius_m"]
    min_clear = cfg["min_clearance_m"]

    def evaluate(Q):
        T6 = arm.batch_fk(Q)
        tip, tool = arm.fingertips(T6, cfg["finger_len_m"])
        to = target[None, :] - tip
        n = np.maximum(np.linalg.norm(to, axis=1), 1e-9)
        cos = np.clip(np.einsum("ni,ni->n", tool, to / n[:, None]), -1, 1)
        ang = np.degrees(np.arccos(cos))
        # body axis distance
        radial = np.hypot(tip[:, 0] - axis_xy[0], tip[:, 1] - axis_xy[1])
        below = tip[:, 2] < axis_z[0]
        above = tip[:, 2] > axis_z[1]
        d_axis = np.where(below, np.hypot(radial, tip[:, 2] - axis_z[0]),
                          np.where(above, np.hypot(radial, tip[:, 2] - axis_z[1]), radial))
        clearance = d_axis - body_radius_m
        reach = np.linalg.norm(T6[:, :3, 3], axis=1)
        good = (d_axis >= bubble) & (clearance >= min_clear) & \
               (reach <= arm.kin.reach_bound) & (ang <= 15.0)
        return np.where(good, ang, 1e6), ang, tip, tool, d_axis, clearance, reach, good

    best = None
    for rnd in range(cfg["refine_rounds"] + 1):
        if rnd == 0:
            Q = _sample(arm, cfg["n_samples"], rng)
        else:
            if best is None:
                break
            Q = _refine(arm, best["q"], max(20000, cfg["n_samples"] // 6), rng, 0.18 ** rnd)
        score, ang, tip, tool, d_axis, clear, reach, good = evaluate(Q)
        i = int(np.argmin(score))
        cand = {"q": Q[i], "ang": float(ang[i]), "good": bool(good[i]),
                "tip": tip[i], "tool": tool[i], "d_axis": float(d_axis[i]),
                "clear": float(clear[i]), "reach": float(reach[i])}
        if best is None or cand["ang"] < best["ang"]:
            best = cand
        if best["good"] and best["ang"] < 0.5:
            break

    T6 = arm.kin.fk(best["q"])
    return {
        "ok": True,
        "arm": arm.arm,
        "feasible": bool(best["good"]),
        "joints_deg": [round(float(x), 2) for x in np.degrees(best["q"])],
        "pointing_error_deg": round(best["ang"], 3),
        "fingertip_base_m": [round(float(x), 4) for x in best["tip"]],
        "tool_axis_base": [round(float(x), 4) for x in best["tool"]],
        "fingertip_to_body_axis_m": round(best["d_axis"], 4),
        "fingertip_clearance_m": round(best["clear"], 4),
        "link6_reach_m": round(best["reach"], 4),
        "reach_bound_m": round(float(arm.kin.reach_bound), 4),
        "gate": {
            "bubble_radius_m": bubble,
            "min_clearance_m": min_clear,
            "outside_bubble": bool(best["d_axis"] >= bubble),
            "clearance_ok": bool(best["clear"] >= min_clear),
            "within_reach": bool(best["reach"] <= arm.kin.reach_bound),
            "pointing_ok": bool(best["ang"] <= 15.0),
            "pass": bool(best["good"]),
        },
        "assumptions": {
            "frame": "arm base_link (chassis mounting pose NOT known)",
            "human_model": "vertical cylinder r=%.3f h=%.3f" % (body_radius_m, 2 * body_half_height_m),
        },
    }


def roll_from_cam_pose(T_base_link_cam):
    """Image roll (deg) from a camera pose in base_link, without a joint pose."""
    R = np.asarray(T_base_link_cam, dtype=float)[:3, :3]
    up = np.array([0.0, 0.0, 1.0])
    right = float(up @ R[:, 0])
    down = float(up @ R[:, 1])
    return float(np.degrees(np.arctan2(right, -down)))


def _standing_joints(height=1.75):
    s = height / 1.75
    j = {"pelvis": [0, 0, 0.95 * s], "neck": [0, 0, 1.50 * s],
         "head": [0, 0, 1.66 * s], "shoulder_mid": [0, 0, 1.45 * s]}
    for side, sign in (("left", 1.0), ("right", -1.0)):
        j[f"{side}_shoulder"] = [0, sign * 0.20 * s, 1.45 * s]
        j[f"{side}_elbow"] = [0, sign * 0.23 * s, 1.15 * s]
        j[f"{side}_wrist"] = [0, sign * 0.23 * s, 0.88 * s]
        j[f"{side}_hip"] = [0, sign * 0.10 * s, 0.95 * s]
        j[f"{side}_knee"] = [0, sign * 0.09 * s, 0.48 * s]
        j[f"{side}_ankle"] = [0, sign * 0.09 * s, 0.08 * s]
    return j
