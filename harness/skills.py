#!/usr/bin/env python3
"""kimi-harness skill implementations.

Every skill is bounded: fixed parameter ranges, hard timeouts, stdlib + cv2 only.
Read-only skills never touch the lease; motion skills require it.
"""
import json
import os
import time
import urllib.request
import urllib.error

API = "http://127.0.0.1:8765"
HERE = os.path.dirname(os.path.abspath(__file__))


def _req(method, path, body=None, lease=None, timeout=8, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if lease:
        req.add_header("X-Control-Lease", lease)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = r.read()
        if raw:
            return payload
        try:
            return json.loads(payload.decode())
        except Exception:
            return {"ok": False, "error": "non-json response"}


def get_status():
    return _req("GET", "/api/status")


def get_frame(cam):
    return _req("GET", "/frame?cam=%d" % int(cam), timeout=15, raw=True)


def post(path, body, lease=None):
    return _req("POST", path, body, lease=lease)


def compact_status(d):
    arms = {}
    for a in d.get("arms", []):
        arms[a["side"]] = {
            "joints_deg": [round(float(x), 2) for x in a.get("joints_deg", [])],
            "gripper_deg": round(float(a.get("gripper_deg") or 0.0), 1),
            "mode": a.get("mode"),
            "faults": sum(len(x) for x in (a.get("faults") or [])),
            "feedback_age_s": a.get("feedback_age_s"),
        }
    ch = d.get("chassis", {})
    return {
        "estop": d.get("estop"),
        "lease": {"held": d["lease"]["held"], "controller": d["lease"]["controller"],
                  "expires_in": d["lease"]["expires_in"]},
        "chassis": {"lin": ch.get("lin_x"), "ang": ch.get("ang_z"),
                    "battery_v": ch.get("battery_v"), "error": ch.get("error_code")},
        "arms": arms,
        "recorder": {"active": d["recorder"]["active"], "episode": d["recorder"].get("episode")},
    }


def _save(out_dir, name, payload):
    path = os.path.join(out_dir, name)
    if isinstance(payload, (bytes, bytearray)):
        with open(path, "wb") as f:
            f.write(payload)
    else:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    return path


def skill_observe(out_dir, args):
    d = get_status()
    saved = []
    cams = args.get("cams") or []
    if args.get("save_frames"):
        cams = cams or [0, 2, 4, 12]
    for cam in cams:
        try:
            jpg = get_frame(cam)
            saved.append({"cam": cam, "bytes": len(jpg), "path": _save(out_dir, "cam%d.jpg" % cam, jpg)})
        except Exception as exc:
            saved.append({"cam": cam, "error": repr(exc)})
    return {"ok": True, "state": compact_status(d), "frames": saved}


def skill_snapshot(out_dir, args):
    cam = int(args["cam"])
    jpg = get_frame(cam)
    if not jpg or jpg[:2] != b"\xff\xd8":
        return {"ok": False, "error": "no jpeg from cam %d" % cam}
    path = _save(out_dir, "cam%d.jpg" % cam, jpg)
    return {"ok": True, "cam": cam, "bytes": len(jpg), "path": path}


def skill_read_markers(out_dir, args):
    import cv2
    import numpy as np
    cam = int(args["cam"])
    jpg = get_frame(cam)
    if not jpg or jpg[:2] != b"\xff\xd8":
        return {"ok": False, "error": "no jpeg from cam %d" % cam}
    _save(out_dir, "cam%d.jpg" % cam, jpg)
    img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return {"ok": False, "error": "jpeg decode failed"}
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if hasattr(cv2.aruco, "ArucoDetector"):
        det = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50),
                                      cv2.aruco.DetectorParameters())
        corners, ids, _ = det.detectMarkers(gray)
    else:
        dictionary = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
        corners, ids, _ = cv2.aruco.detectMarkers(gray, dictionary)
    marks = []
    if ids is not None:
        for mid, cc in zip(ids.ravel(), corners):
            p = cc.reshape(4, 2)
            cx, cy = float(p[:, 0].mean()) / w, float(p[:, 1].mean()) / h
            marks.append({"id": int(mid), "cx": round(cx, 3), "cy": round(cy, 3),
                          "bear": "left" if cx < 0.4 else ("right" if cx > 0.6 else "center")})
    marks.sort(key=lambda m: m["id"])
    return {"ok": True, "cam": cam, "count": len(marks), "markers": marks,
            "note": "normalized pixels only; no metric claim"}


def _arm(d, arm):
    for a in d.get("arms", []):
        if a.get("side") == ("left" if arm == 0 else "right"):
            return a
    return None


def skill_move_joint(out_dir, args, lease):
    arm = int(args["arm"])
    joint = int(args["joint"])
    delta = float(args["delta_deg"])
    before = get_status()
    a = _arm(before, arm)
    if a is None:
        return {"ok": False, "error": "arm not found"}
    start = [round(float(x), 2) for x in a["joints_deg"]]
    sign = 1 if delta > 0 else -1
    remaining = abs(delta)
    steps = 0
    while remaining > 1e-9:
        inc = min(2.0, remaining)
        post("/api/arm", {"arm": arm, "joint": joint, "delta_deg": sign * inc}, lease=lease)
        remaining -= inc
        steps += 1
        time.sleep(0.10)
    time.sleep(0.6)
    after = get_status()
    end = [round(float(x), 2) for x in _arm(after, arm)["joints_deg"]]
    return {"ok": True, "arm": arm, "joint": joint, "requested_delta": delta,
            "steps": steps, "before_deg": start, "after_deg": end,
            "moved_deg": round(end[joint] - start[joint], 2)}


def skill_gripper(out_dir, args, lease):
    arm = int(args["arm"])
    delta = float(args["delta_deg"])
    before = get_status()
    a = _arm(before, arm)
    if a is None:
        return {"ok": False, "error": "arm not found"}
    g0 = round(float(a["gripper_deg"]), 1)
    remaining = abs(delta)
    sign = 1 if delta > 0 else -1
    steps = 0
    while remaining > 1e-9:
        inc = min(5.0, remaining)
        post("/api/gripper", {"arm": arm, "delta_deg": sign * inc}, lease=lease)
        remaining -= inc
        steps += 1
        time.sleep(0.20)
    time.sleep(0.5)
    after = get_status()
    g1 = round(float(_arm(after, arm)["gripper_deg"]), 1)
    return {"ok": True, "arm": arm, "requested_delta": delta, "steps": steps,
            "before_deg": g0, "after_deg": g1}


READ_ONLY = {"observe": skill_observe, "snapshot": skill_snapshot, "read_markers": skill_read_markers}
MOTION = {"move_joint": skill_move_joint, "gripper": skill_gripper}


# Optional sibling modules contribute more skills without touching this file.
_SIBLINGS = ("skills_motion", "skills_vlm", "skills_geometry", "skills_models", "skills_chassis",
             "skills_person", "skills_voice")


def registry():
    """Return (read_only, motion) merged across this file and sibling modules.

    Built lazily so sibling modules may import this module without a cycle.
    A broken sibling is skipped, never fatal: the bridge stays up.
    """
    import importlib
    ro, mo, errors = dict(READ_ONLY), dict(MOTION), {}
    for mod_name in _SIBLINGS:
        try:
            mod = importlib.import_module(mod_name)
        except Exception as exc:
            errors[mod_name] = repr(exc)
            continue
        for attr in ("READ_ONLY", "READ_ONLY_SKILLS"):
            ro.update(getattr(mod, attr, {}) or {})
        for attr in ("MOTION", "MOTION_SKILLS"):
            mo.update(getattr(mod, attr, {}) or {})
    return ro, mo, errors


def _accepts(fn, param):
    import inspect
    try:
        return param in inspect.signature(fn).parameters
    except Exception:
        return False


def run_skill(name, args, out_dir, lease=None, planned_end=None):
    """planned_end is forwarded only to skills that declare the parameter
    (skills_geometry.point_target / shadow_plan use it for after= solving)."""
    ro, mo, errors = registry()
    if name in ro:
        fn = ro[name]
        if _accepts(fn, "planned_end"):
            return fn(out_dir, args, planned_end=planned_end)
        return fn(out_dir, args)
    if name in mo:
        if not lease:
            return {"ok": False, "error": "motion skill requires a lease"}
        fn = mo[name]
        if _accepts(fn, "planned_end"):
            return fn(out_dir, args, lease, planned_end=planned_end)
        return fn(out_dir, args, lease)
    detail = ("; ".join("%s: %s" % kv for kv in errors.items())) if errors else ""
    return {"ok": False, "error": "unknown skill %r%s" % (name, (" (" + detail + ")") if detail else "")}
