"""Offline hand-eye consistency spot check for the 2026-12-09 board run (read-only).

Inputs (all fetched from the robot, nothing executed on it):
  assets/board_cam0.json, board_cam2.json      today's board_in_camera results
  assets/epochB_cam0.json, epochB_cam2.json    2026-11-30 dual-arm view of one board
  assets/handeye_solution.json                 left  wrist hand-eye (T_link6<-cam)
  assets/right_handeye_solution.json           right wrist hand-eye
  assets/piper_description.urdf                FK model
"""
import json
import math
from pathlib import Path

import numpy as np

from piper_kinematics import PiperKinematics

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
k = PiperKinematics(ASSETS / "piper_description.urdf")

HE = {
    "left": json.loads((ASSETS / "handeye_solution.json").read_text(encoding="utf-8")),
    "right": json.loads((ASSETS / "right_handeye_solution.json").read_text(encoding="utf-8")),
}

EPOCHS = {
    "today": {
        "left": ("board_cam2.json", np.radians([24.18, 0.0, -0.78, -51.74, 12.18, 30.82])),
        "right": ("board_cam0.json", np.radians([9.81, 0.24, 0.0, 2.95, 26.93, -9.36])),
    },
    "20261130": {
        "left": ("epochB_cam2.json", np.radians([-9.34, 0.88, -9.15, -88.29, 11.45, 12.42])),
        "right": ("epochB_cam0.json", np.radians([-8.4, 60.0, -50.43, 63.43, 12.85, 50.92])),
    },
}


def load(epoch, arm):
    fn, q = EPOCHS[epoch][arm]
    board = json.loads((ASSETS / fn).read_text(encoding="utf-8"))
    T = k.fk(q) @ np.asarray(HE[arm]["camera_to_link6"], dtype=float)
    ids = [d["id"] for d in board["detail"]]
    P_cam = np.array([d["tvec_m"] for d in board["detail"]])
    P_base = (T[:3, :3] @ P_cam.T).T + T[:3, 3]
    return {"board": board, "T": T, "ids": ids, "cam": P_cam, "base": P_base}


def plane_fit(pts):
    c = pts.mean(axis=0)
    _, _, vt = np.linalg.svd(pts - c)
    n = vt[2]
    if n[2] < 0:
        n = -n
    r = (pts - c) @ n
    return c, n, float(np.sqrt(np.mean(r ** 2)))


def kabsch(A, B):
    """rigid transform mapping A onto B"""
    ca, cb = A.mean(0), B.mean(0)
    H = (A - ca).T @ (B - cb)
    u, _, vt = np.linalg.svd(H)
    d = np.sign(np.linalg.det(vt.T @ u.T))
    R = vt.T @ np.diag([1, 1, d]) @ u.T
    t = cb - R @ ca
    fitted = (R @ (A - ca).T).T + cb
    rms = float(np.sqrt(np.mean(np.sum((fitted - B) ** 2, axis=1))))
    return R, t, rms


def lattice_pitch(pts, lo=0.050, hi=0.080):
    """best square-lattice pitch for a set of coplanar marker centres"""
    n = len(pts)
    ds = [float(np.linalg.norm(pts[i] - pts[j])) for i in range(n) for j in range(i + 1, n)]
    if len(ds) < 3:
        return None
    cand = sorted({round(math.hypot(a, b), 6) for a in range(0, 7) for b in range(0, 7)
                   if math.hypot(a, b) > 0})
    best = None
    for p in np.arange(lo, hi, 5e-5):
        err = 0.0
        for d in ds:
            r = d / p
            near = min(cand, key=lambda c: abs(c - r))
            err += (d - p * near) ** 2
        if best is None or err < best[1]:
            best = (float(p), err)
    p = best[0]
    res = []
    for d in ds:
        r = d / p
        near = min(cand, key=lambda c: abs(c - r))
        res.append(d - p * near)
    return p, float(np.sqrt(np.mean(np.square(res)))), ds


out = {}

for epoch in ("today", "20261130"):
    out[epoch] = {}
    for arm in ("left", "right"):
        L = load(epoch, arm)
        c_cam, n_cam, rms_cam = plane_fit(L["cam"])
        c_base, n_base, rms_base = plane_fit(L["base"])
        if n_cam[2] > 0:
            n_cam = -n_cam
        entry = {
            "cam": L["board"]["cam"],
            "marker_ids": L["ids"],
            "n_markers": len(L["ids"]),
            "plane_rms_mm": round(1000 * rms_base, 2),
            "normal_base": n_base.round(4).tolist(),
            "normal_tilt_above_horizontal_deg": round(
                math.degrees(math.asin(float(np.clip(abs(n_base[2]), 0, 1)))), 2),
            "centre_base_m": c_base.round(4).tolist(),
            "cam_to_plane_m": round(float(abs(n_cam @ c_cam)), 4),
            "marker_side_used_m": L["board"]["marker_side_m"],
            "marker_side_handeye_m": HE[arm]["marker_side_m"],
        }
        lat = lattice_pitch(L["cam"])
        if lat:
            entry["lattice_pitch_m"] = round(lat[0], 5)
            entry["lattice_residual_mm"] = round(1000 * lat[1], 2)
            entry["pairwise_cam_mm"] = [round(1000 * d, 1) for d in lat[2]]
        out[epoch][arm] = entry

# --- epoch B: both arms saw the same 6 markers at one joint pose ---------------
Lb = load("20261130", "left")
Rb = load("20261130", "right")
common = sorted(set(Lb["ids"]) & set(Rb["ids"]))
iL = [Lb["ids"].index(i) for i in common]
iR = [Rb["ids"].index(i) for i in common]
R_lr, t_lr, rms_lr = kabsch(Rb["base"][iR], Lb["base"][iL])
out["epochB_cross_arm"] = {
    "common_marker_ids": common,
    "n_common": len(common),
    "joints_identical_between_the_two_observations": True,
    "kabsch_residual_rms_mm": round(1000 * rms_lr, 2),
    "right_base_to_left_base_translation_mm": np.round(1000 * t_lr, 1).tolist(),
    "separation_m": round(float(np.linalg.norm(t_lr)), 4),
    "rotation_deg": round(math.degrees(math.acos(
        float(np.clip((np.trace(R_lr) - 1) / 2, -1, 1)))), 2),
}

# --- carry that transform to today ---------------------------------------------
Lt = load("today", "left")
Rt = load("today", "right")
c_plane, n_plane, _ = plane_fit(Lt["base"])
shifted = (R_lr @ Rt["base"].T).T + t_lr
dist_to_plane = (shifted - c_plane) @ n_plane
out["today_residual_using_epochB_mount"] = {
    "caveat": "assumes the two hand-eye solutions are unchanged since 2026-11-30 "
              "and that today's 3 right-arm markers belong to the same lattice",
    "right_marker_ids": Rt["ids"],
    "out_of_plane_mm": np.round(1000 * dist_to_plane, 1).tolist(),
    "out_of_plane_rms_mm": round(1000 * float(np.sqrt(np.mean(dist_to_plane ** 2))), 1),
    "left_plane_rms_mm": round(1000 * float(np.sqrt(np.mean(
        ((Lt["base"] - c_plane) @ n_plane) ** 2))), 1),
}

print(json.dumps(out, ensure_ascii=False, indent=2))
