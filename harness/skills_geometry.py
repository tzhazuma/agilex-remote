#!/usr/bin/env python3
"""Perception skills: metric geometry from wrist cameras.

Deliberately FK-free: everything is expressed in the *camera* frame, so this
module needs no MuJoCo, no robot model, and no base mounting assumption.
Outputs carry their own units and a validity flag; nothing here is a metric
claim about the robot base.

Camera intrinsics and the marker side come from geometry.json, which records
where each number came from.
"""
import json
import os

import cv2
import numpy as np

import skills as SK

HERE = os.path.dirname(os.path.abspath(__file__))
GEO = os.path.join(HERE, "geometry.json")


def _geometry():
    with open(GEO, encoding="utf-8") as f:
        return json.load(f)


def _detect(gray):
    if hasattr(cv2.aruco, "ArucoDetector"):
        det = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50),
                                      cv2.aruco.DetectorParameters())
        return det.detectMarkers(gray)
    dictionary = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
    return cv2.aruco.detectMarkers(gray, dictionary)


def _plane_from_points(pts):
    """Fit a plane to >=3 points; return normal (unit) and rms residual."""
    c = pts.mean(axis=0)
    _, _, vh = np.linalg.svd(pts - c, full_matrices=False)
    n = vh[-1]
    if n @ c > 0:          # keep the normal pointing away from the camera
        n = -n
    resid = (pts - c) @ n
    return n / np.linalg.norm(n), float(np.sqrt(np.mean(resid ** 2))), c


def skill_board_in_camera(out_dir, args):
    cam = int(args.get("cam", 0))
    g = _geometry()
    cam_cfg = g["cameras"].get(str(cam))
    if cam_cfg is None:
        return {"ok": False, "error": "no intrinsics recorded for cam %d" % cam}
    side = float(g["marker_side_m"])
    half = side / 2.0
    obj = np.array([[-half, half, 0], [half, half, 0], [half, -half, 0], [-half, -half, 0]], float)
    K = np.array(cam_cfg["K"], float)
    D = np.array(cam_cfg["dist"], float)

    jpg = SK.get_frame(cam)
    if not jpg or jpg[:2] != b"\xff\xd8":
        return {"ok": False, "error": "no jpeg from cam %d" % cam}
    SK._save(out_dir, "cam%d.jpg" % cam, jpg)
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return {"ok": False, "error": "jpeg decode failed"}
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    corners, ids, _ = _detect(gray)
    if ids is None:
        return {"ok": True, "cam": cam, "markers": 0, "valid": False,
                "note": "no ArUco visible; board geometry unavailable"}

    marks = []
    centres = []
    for mid, cc in zip(ids.ravel(), corners):
        p = cc.reshape(4, 2).astype(np.float64)
        ok, rvec, tvec = cv2.solvePnP(obj, p, K, D, flags=cv2.SOLVEPNP_IPPE_SQUARE)
        if not ok:
            continue
        proj, _ = cv2.projectPoints(obj, rvec, tvec, K, D)
        err = float(np.mean(np.linalg.norm(proj.reshape(4, 2) - p, axis=1)))
        R, _ = cv2.Rodrigues(rvec)
        z = tvec.reshape(3)[2]
        marks.append({"id": int(mid),
                      "tvec_m": [round(float(x), 4) for x in tvec.reshape(3)],
                      "distance_m": round(float(np.linalg.norm(tvec)), 4),
                      "normal_cam": [round(float(x), 4) for x in R[:, 2]],
                      "reprojection_px": round(err, 3)})
        centres.append(tvec.reshape(3))

    if len(marks) < 3:
        marks.sort(key=lambda m: m["id"])
        return {"ok": True, "cam": cam, "markers": len(marks), "valid": False,
                "detail": marks,
                "note": "need >=3 markers for a plane fit"}

    n, rms, c = _plane_from_points(np.array(centres))
    optical = np.array([0.0, 0.0, 1.0])
    tilt = float(np.degrees(np.arccos(np.clip(abs(n @ optical), -1, 1))))
    dists = [m["distance_m"] for m in marks]
    out = {
        "ok": True, "cam": cam, "markers": len(marks), "valid": True,
        "marker_side_m": side,
        "plane": {"normal_cam": [round(float(x), 4) for x in n],
                  "centre_cam_m": [round(float(x), 4) for x in c],
                  "rms_mm": round(rms * 1000, 2),
                  "tilt_deg_from_optical_axis": round(tilt, 1)},
        "distance_m": {"min": round(min(dists), 4), "max": round(max(dists), 4),
                       "mean": round(float(np.mean(dists)), 4)},
        "detail": sorted(marks, key=lambda m: m["id"]),
        "sources": {"intrinsics": cam_cfg.get("source"), "marker_side": g.get("side_source")},
        "caveats": [
            "marker side is a grid-consistency estimate, ~3-5% scale uncertainty",
            "plane RMS rises when markers are near the image border (lens model)",
        ],
    }
    SK._save(out_dir, "board_in_camera.json", out)
    return out



def skill_board_probe(out_dir, args):
    """L3 perception fusion: ask every calibrated wrist camera, keep the best view.

    Read-only. Returns the winner plus a ranked list, so a planner can decide
    which arm has the board without another round-trip.
    """
    cams = args.get("cams") or [0, 2]
    if not isinstance(cams, list) or not cams:
        return {"ok": False, "error": "cams must be a non-empty list"}
    if any(int(c) not in (0, 2) for c in cams):
        return {"ok": False, "error": "only calibrated wrist cameras 0 and 2 are allowed"}
    views = []
    for cam in cams:
        try:
            out = skill_board_in_camera(out_dir, {"cam": int(cam)})
        except Exception as exc:
            views.append({"cam": int(cam), "ok": False, "error": repr(exc)})
            continue
        views.append(out)
    valid = [v for v in views if v.get("ok") and v.get("valid")]
    for v in views:
        v.pop("detail", None) if not v.get("valid") else None
    if not valid:
        return {"ok": True, "best": None, "views": views, "valid": False,
                "note": "no calibrated camera sees >=3 markers"}
    # coverage first (how much of the board is seen), precision second
    valid.sort(key=lambda v: (-v["markers"], v["plane"]["rms_mm"]))
    best = valid[0]
    return {
        "ok": True, "valid": True,
        "best": {"cam": best["cam"], "markers": best["markers"],
                 "distance_m": best["distance_m"],
                 "tilt_deg": best["plane"]["tilt_deg_from_optical_axis"],
                 "rms_mm": best["plane"]["rms_mm"]},
        "views": views,
        "recommendation": "board best seen by cam %d (%d markers, %.2f-%.2f m away, %.1f deg tilt, rms %.1f mm)"
                          % (best["cam"], best["markers"], best["distance_m"]["min"],
                             best["distance_m"]["max"],
                             best["plane"]["tilt_deg_from_optical_axis"],
                             best["plane"]["rms_mm"]),
    }

READ_ONLY = {"board_in_camera": skill_board_in_camera,
             "board_probe": skill_board_probe}
MOTION = {}
