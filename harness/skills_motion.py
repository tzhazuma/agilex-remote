#!/usr/bin/env python3
"""kimi-harness motion skills: bounded, closed-loop where feedback exists.

Imported by bridge.py alongside skills.py; every function here returns a dict
with an ``ok`` bool and never raises for bad arguments.  Only stdlib is used
plus the helpers in skills.py (``_req``/``get_status``/``post``/``_save``).

Feedback honesty:
  * joints / gripper -> absolute encoders, so we always read back and compare.
  * chassis translation -> odom_x/odom_y, used as a closed loop (with a
    two-sample liveness probe so we never drive blind on a dead odom).
  * chassis rotation -> no yaw feedback at all, so turn_angle is open loop.
"""
import json
import math
import os
import re
import time

import skills as SK
from skills import _req, get_status, post, _save

HERE = os.path.dirname(os.path.abspath(__file__))
LIMIT_FRAGMENT = os.path.join(HERE, "catalog_fragments", "motion.json")

# ---------------------------------------------------------------- constants
DEFAULT_LIMITS = {
    "move_joint": 40.0,
    "set_gripper": 20.0,
    "drive_distance": 20.0,
    "drive_stop": 10.0,
    "turn_angle": 10.0,
}

JOINT_STEP_DEG = 2.0
GRIPPER_STEP_DEG = 5.0
ARM_STEP_S = 0.10
GRIPPER_STEP_S = 0.20
READBACK_WAIT_S = 0.60
GRIPPER_READBACK_S = 0.50

TICK_S = 0.10                 # 10 Hz drive command loop
ODOM_PROBE_S = 0.30           # gap between the two liveness samples
ODOM_PROBE_MIN_M = 0.001      # two samples closer than this count as "same"
TOL_M = 0.005                 # 5 mm finish tolerance
OPPOSITE_EPS_M = 0.002        # 2 mm retreat along the locked travel axis counts as opposite
MAX_OPPOSITE = 3
TURN_RATE_RAD_S = 0.35

LAG_TOL_DEG = 2.0


def _load_limits():
    limits = dict(DEFAULT_LIMITS)
    try:
        with open(LIMIT_FRAGMENT, encoding="utf-8") as f:
            frag = json.load(f)
        for spec in frag.get("skills") or []:
            v = spec.get("limit_s")
            if isinstance(v, (int, float)) and v > 0:
                limits[spec["name"]] = float(v)
    except Exception:
        pass
    return limits


LIMITS = _load_limits()


def _limit(name):
    return float(LIMITS.get(name) or DEFAULT_LIMITS.get(name) or 30.0)


# ---------------------------------------------------------------- arg guards
def _int(args, key, lo, hi):
    """Enum-like integer (arm/joint): out of range is a caller bug, not a clamp.

    Silently clamping an arm index would drive the wrong arm, so reject.
    """
    v = args.get(key)
    if v is None or isinstance(v, bool):
        raise ValueError("%r must be an integer" % key)
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError("%r must be an integer" % key)
    if float(v) != float(n):
        raise ValueError("%r must be an integer" % key)
    if not lo <= n <= hi:
        raise ValueError("%r out of range [%d, %d]" % (key, lo, hi))
    return n


def _num(args, key, lo, hi, default=None):
    """float() the value, check finiteness, clamp to [lo, hi].

    Returns (value, clamped).
    """
    v = args.get(key, default)
    if v is None:
        raise ValueError("missing %r" % key)
    if isinstance(v, bool):
        raise ValueError("%r must be a number" % key)
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("%r must be a number" % key)
    if not math.isfinite(f):
        raise ValueError("%r must be finite" % key)
    c = max(lo, min(hi, f))
    return c, (c != f)


def _arm_state(d, arm):
    side = "left" if arm == 0 else "right"
    for a in d.get("arms") or []:
        if a.get("side") == side:
            return a
    return None


def _r(x, nd=4):
    return round(float(x), nd)


def _zero(lease, reason="stop"):
    """Send one zero velocity. Never raises; always returns a receipt."""
    rec = {"reason": reason, "ts": time.time()}
    try:
        resp = _req("POST", "/api/drive", {"lin": 0.0, "ang": 0.0}, lease=lease, timeout=3)
        rec["sent"] = True
        rec["response"] = resp
    except Exception as exc:
        rec["sent"] = False
        rec["error"] = repr(exc)
    rec["ts"] = round(rec["ts"], 3)
    return rec


# ---------------------------------------------------------------- joints
def skill_move_joint(out_dir, args, lease):
    name = "move_joint"
    try:
        arm = _int(args, "arm", 0, 1)
        joint = _int(args, "joint", 0, 5)
        delta, clamped = _num(args, "delta_deg", -10.0, 10.0)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    limit = _limit(name)
    out_dir = out_dir or "."
    os.makedirs(out_dir, exist_ok=True)

    why = _throttle_check(arm, joint, delta)
    if why:
        result = {"ok": False, "skill": name, "error": why, "throttled": True,
                  "window_s": THROTTLE_WINDOW_S, "max_deg": THROTTLE_MAX_DEG}
        result["artifact"] = _save(out_dir, name + ".json", result)
        return result

    before = get_status()
    a = _arm_state(before, arm)
    if a is None:
        return {"ok": False, "error": "arm %d not found" % arm}
    joints = [float(x) for x in (a.get("joints_deg") or [])]
    if len(joints) <= joint:
        return {"ok": False, "error": "joint feedback missing for arm %d" % arm}
    start = joints[joint]
    target = start + delta

    sign = 1.0 if delta > 0 else -1.0
    remaining = abs(delta)
    steps = 0
    t0 = time.time()
    timed_out = False
    error = None
    try:
        while remaining > 1e-6:
            if time.time() - t0 > limit:
                timed_out = True
                break
            inc = min(JOINT_STEP_DEG, remaining)
            post("/api/arm", {"arm": arm, "joint": joint, "delta_deg": _r(sign * inc, 3)}, lease=lease)
            remaining -= inc
            steps += 1
            time.sleep(ARM_STEP_S)
        time.sleep(READBACK_WAIT_S)
    except Exception as exc:
        error = repr(exc)

    after_deg = None
    end = None
    try:
        after = get_status()
        a2 = _arm_state(after, arm)
        if a2 is not None:
            end = [round(float(x), 2) for x in (a2.get("joints_deg") or [])]
            after_deg = end[joint] if len(end) > joint else None
    except Exception as exc:
        error = error or repr(exc)

    result = {
        "ok": not timed_out and error is None and after_deg is not None,
        "skill": name,
        "arm": arm,
        "joint": joint,
        "requested_delta": _r(delta, 3),
        "clamped": clamped,
        "before_deg": [round(x, 2) for x in joints],
        "after_deg": end,
        "moved_deg": round(after_deg - start, 2) if after_deg is not None else None,
        "target_deg": round(target, 2),
        "residual_deg": round(target - after_deg, 2) if after_deg is not None else None,
        "steps": steps,
        "duration_s": round(time.time() - t0, 2),
        "limit_s": limit,
    }
    if timed_out:
        result["error"] = "timeout after %.1fs" % limit
    elif error:
        result["error"] = error
    if after_deg is not None and abs(target - after_deg) > LAG_TOL_DEG:
        result["lag_warning"] = True

    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


# ---------------------------------------------------------------- gripper
def skill_set_gripper(out_dir, args, lease):
    name = "set_gripper"
    try:
        arm = _int(args, "arm", 0, 1)
        target, clamped = _num(args, "target_deg", 0.0, 70.0)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    limit = _limit(name)
    out_dir = out_dir or "."
    os.makedirs(out_dir, exist_ok=True)

    before = get_status()
    a = _arm_state(before, arm)
    if a is None:
        return {"ok": False, "error": "arm %d not found" % arm}
    g0 = float(a.get("gripper_deg") or 0.0)

    delta = target - g0
    sign = 1.0 if delta > 0 else -1.0
    remaining = abs(delta)
    steps = 0
    t0 = time.time()
    timed_out = False
    error = None
    try:
        while remaining > 0.05:
            if time.time() - t0 > limit:
                timed_out = True
                break
            inc = min(GRIPPER_STEP_DEG, remaining)
            post("/api/gripper", {"arm": arm, "delta_deg": _r(sign * inc, 2)}, lease=lease)
            remaining -= inc
            steps += 1
            time.sleep(GRIPPER_STEP_S)
        time.sleep(GRIPPER_READBACK_S)
    except Exception as exc:
        error = repr(exc)

    g1 = None
    try:
        after = get_status()
        a2 = _arm_state(after, arm)
        if a2 is not None:
            g1 = round(float(a2.get("gripper_deg") or 0.0), 1)
    except Exception as exc:
        error = error or repr(exc)

    result = {
        "ok": not timed_out and error is None and g1 is not None,
        "skill": name,
        "arm": arm,
        "target_deg": round(target, 1),
        "clamped": clamped,
        "before_deg": round(g0, 1),
        "after_deg": g1,
        "residual_deg": round(target - g1, 1) if g1 is not None else None,
        "steps": steps,
        "duration_s": round(time.time() - t0, 2),
        "limit_s": limit,
    }
    if timed_out:
        result["error"] = "timeout after %.1fs" % limit
    elif error:
        result["error"] = error

    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


# ---------------------------------------------------------------- chassis
# ---------------------------------------------------------------- wheel counts
COUNTS_PER_M = None          # filled by the calibration file when present
CALIB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chassis_calib.json")


def _calib():
    global COUNTS_PER_M
    if COUNTS_PER_M is not None:
        return COUNTS_PER_M
    try:
        with open(CALIB_FILE, encoding="utf-8") as f:
            COUNTS_PER_M = float(json.load(f)["counts_per_m"])
    except Exception:
        COUNTS_PER_M = 0.0
    return COUNTS_PER_M


def _wheel_counts():
    """Mean of the two wheel counters from CAN 0x311, or None.

    The server's odom_x/odom_y never move on this robot, so 0x311 is the only
    working distance channel. -T is an inactivity timer and never fires on a
    busy bus, so bound the capture by frame count instead.
    """
    import shutil
    import subprocess
    exe = shutil.which("candump")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-n", "12", "any,311:7ff"],
                             capture_output=True, text=True, timeout=6).stdout
    except Exception:
        return None
    vals = []
    for line in out.splitlines():
        m = re.search(r"311\s+\[8\]\s+((?:[0-9A-Fa-f]{2}\s*){8})", line)
        if not m:
            continue
        raw = bytes(int(h, 16) for h in m.group(1).split())
        vals.append((int.from_bytes(raw[0:4], "big", signed=True)
                     + int.from_bytes(raw[4:8], "big", signed=True)) / 2.0)
    if len(vals) < 2:
        return None
    return vals[-1]


def _odom():
    """Current (x, y) odometry, or None when the field is missing/bogus."""
    try:
        st = get_status()
    except Exception:
        return None
    ch = st.get("chassis") or {}
    x, y = ch.get("odom_x"), ch.get("odom_y")
    if x is None or y is None:
        return None
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return None
    return fx, fy


ODOM_START_DEADLINE_S = 3.0   # how long the base may take to show any displacement


def _odom_probe():
    """Existence/finiteness only.

    Idle odometry legitimately does not change, so "two equal samples" is NOT a
    liveness test - it is a false negative that blocks every drive on a parked
    robot. Real liveness is checked while driving: if the base shows no
    displacement within ODOM_START_DEADLINE_S, the skill aborts and zeroes.
    """
    s1 = _odom()
    time.sleep(min(ODOM_PROBE_S, 0.15))
    s2 = _odom()
    return s1, s2, s1 is not None and s2 is not None


# ---------------------------------------------------------------- joint throttle
# One joint hammered in quick succession is what overheated J5 on 2026-12-01:
# 8 x 10 deg in ~4 s. Refuse when a single joint accumulates too much travel in
# a short window, regardless of how the calls are split.
THROTTLE_WINDOW_S = 10.0
THROTTLE_MAX_DEG = 20.0
_recent_moves = {}


def _throttle_check(arm, joint, delta):
    key = (int(arm), int(joint))
    now = time.time()
    hist = [(t, d) for t, d in _recent_moves.get(key, []) if now - t <= THROTTLE_WINDOW_S]
    used = sum(abs(d) for _, d in hist)
    if used + abs(delta) > THROTTLE_MAX_DEG:
        _recent_moves[key] = hist
        return ("joint %d on arm %d already moved %.0f deg in the last %.0f s; "
                "limit is %.0f deg - wait or split the motion across joints"
                % (joint, arm, used, THROTTLE_WINDOW_S, THROTTLE_MAX_DEG))
    hist.append((now, delta))
    _recent_moves[key] = hist
    return None


def _drive_by_counts(out_dir, name, dist, speed, limit, lease, calib):
    """Closed-loop distance on CAN 0x311 (the only channel that moves here)."""
    planned = abs(dist)
    sign = 1.0 if dist >= 0 else -1.0
    c0 = _wheel_counts()
    if c0 is None:
        return None
    origin = c0
    samples = []
    t0 = time.time()
    aborted = None
    measured = 0.0
    steps = 0
    try:
        while True:
            elapsed = time.time() - t0
            if elapsed > limit:
                aborted = "timeout after %.1fs" % limit
                break
            post("/api/drive", {"lin": _r(sign * speed, 3), "ang": 0.0}, lease=lease)
            steps += 1
            time.sleep(TICK_S)
            c = _wheel_counts()
            if c is None:
                aborted = "wheel counters lost mid-drive"
                break
            delta = (c - origin) * sign
            measured = abs(delta) / calib
            samples.append({"t": round(time.time() - t0, 3), "counts": c,
                            "measured_m": round(measured, 4),
                            "err_mm": round((measured - planned) * 1000.0, 1)})
            if measured >= planned - TOL_M:
                break
    except Exception as exc:
        aborted = "exception: %r" % exc
    zero = _zero(lease, reason="drive_distance (counts) finish")
    result = {
        "ok": aborted is None,
        "skill": name,
        "distance_source": "can_0x311",
        "counts_per_m": calib,
        "requested_m": _r(dist, 3),
        "planned_m": _r(planned, 3),
        "speed_mps": _r(speed, 3),
        "direction": "forward" if sign > 0 else "reverse",
        "counts_origin": origin,
        "measured_m": _r(measured, 4),
        "error_mm": round((measured - planned) * 1000.0, 1),
        "duration_s": round(time.time() - t0, 2),
        "limit_s": limit,
        "steps": steps,
        "aborted": aborted is not None,
        "samples": samples[-8:],
        "zero_velocity": zero,
        "note": "odom_x/odom_y never move on this robot; distance comes from 0x311",
    }
    if aborted:
        result["error"] = aborted
    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


def skill_drive_distance(out_dir, args, lease):
    name = "drive_distance"
    try:
        dist, clamped = _num(args, "distance_m", -0.25, 0.25)
        speed, _ = _num(args, "speed_mps", 0.03, 0.12, default=0.08)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    limit = _limit(name)
    out_dir = out_dir or "."
    os.makedirs(out_dir, exist_ok=True)
    planned = abs(dist)
    sign = 1.0 if dist >= 0 else -1.0

    calib = _calib()
    if calib and _wheel_counts() is not None:
        res = _drive_by_counts(out_dir, name, dist, speed, limit, lease, calib)
        if res is not None:
            return res

    s1, s2, live = _odom_probe()
    if not live:
        result = {
            "ok": False,
            "skill": name,
            "error": "odometry unavailable (field missing or non-finite)",
            "aborted": True,
            "requested_m": _r(dist, 3),
            "planned_m": _r(planned, 3),
            "clamped": clamped,
            "odom_samples": [s1, s2],
            "commands_sent": 0,
            "note": "refused to drive without working odometry",
        }
        result["artifact"] = _save(out_dir, name + ".json", result)
        return result

    origin = s2
    probe = None
    if planned >= 0.001 and s1 == s2:
        # parked robot: odometry cannot be proven from a static sample, so
        # take one tiny step (<=2 cm) and verify the odometer responded
        pulse_speed = min(speed, 0.05)
        pulse_s = 0.35
        try:
            post("/api/drive", {"lin": _r(sign * pulse_speed, 3), "ang": 0.0}, lease=lease)
            time.sleep(pulse_s)
            post("/api/drive", {"lin": 0.0, "ang": 0.0}, lease=lease)
            time.sleep(0.2)
            p_after = _odom()
        except Exception as exc:
            p_after = None
        moved = 0.0 if p_after is None else math.hypot(p_after[0] - s2[0], p_after[1] - s2[1])
        probe = {"speed_mps": _r(pulse_speed, 3), "pulse_s": pulse_s,
                 "moved_m": _r(moved, 4)}
        if moved < 0.002:
            zero = _zero(lease, reason="drive_distance odom probe failed")
            result = {"ok": False, "skill": name, "error":
                      "odometry unavailable (no displacement from a %.0f mm probe)"
                      % (moved * 1000),
                      "aborted": True, "probe": probe, "zero_velocity": zero,
                      "commands_sent": 0, "probe_commands": 2,
                      "note": "refused to drive a full distance on dead odometry"}
            result["artifact"] = _save(out_dir, name + ".json", result)
            return result
        origin = p_after
        planned_remaining = max(0.0, planned - moved)
    else:
        planned_remaining = planned
    planned = planned_remaining
    samples = []
    steps = 0
    aborted = None
    error = None
    measured = 0.0
    travel = None          # unit vector locked from the first real displacement
    prev = origin
    opposite = 0
    t0 = time.time()

    try:
        if planned >= 0.001:
            while True:
                elapsed = time.time() - t0
                if elapsed > limit:
                    aborted = "timeout after %.1fs" % limit
                    break
                post("/api/drive", {"lin": _r(sign * speed, 3), "ang": 0.0}, lease=lease)
                steps += 1
                time.sleep(TICK_S)
                p = _odom()
                if p is None:
                    aborted = "odometry lost mid-drive"
                    break
                dx, dy = p[0] - origin[0], p[1] - origin[1]
                norm = math.hypot(dx, dy)
                if travel is None and norm >= ODOM_PROBE_MIN_M:
                    travel = (dx / norm, dy / norm)
                if travel is None and (time.time() - t0) > ODOM_START_DEADLINE_S and probe is None:
                    aborted = ("odometry not responding: no displacement in %.1fs"
                               % ODOM_START_DEADLINE_S)
                    break
                if travel is not None:
                    progress = dx * travel[0] + dy * travel[1]
                    step_along = ((p[0] - prev[0]) * travel[0] + (p[1] - prev[1]) * travel[1])
                    if step_along < -OPPOSITE_EPS_M:
                        opposite += 1
                else:
                    progress = norm
                prev = p
                measured = progress
                samples.append({"t": round(time.time() - t0, 3), "x": _r(p[0]), "y": _r(p[1]),
                                "progress_m": _r(progress), "euclid_m": _r(norm),
                                "err_mm": round((progress - planned) * 1000.0, 1)})
                if progress >= planned - TOL_M:
                    break
                if opposite > MAX_OPPOSITE:
                    aborted = "displacement reversing (%d opposite samples)" % opposite
                    break
    except Exception as exc:
        if hasattr(exc, "close"):
            try:
                exc.close()
            except Exception:
                pass
        aborted = "exception: %r" % exc
        error = repr(exc)

    zero = _zero(lease, reason="drive_distance finish")

    result = {
        "ok": aborted is None and error is None,
        "skill": name,
        "requested_m": _r(dist, 3),
        "planned_m": _r(planned, 3),
        "clamped": clamped,
        "speed_mps": _r(speed, 3),
        "direction": "forward" if sign > 0 else "reverse",
        "origin": [_r(origin[0]), _r(origin[1])],
        "travel_direction": [_r(travel[0], 3), _r(travel[1], 3)] if travel else None,
        "measured_m": _r(measured, 4),
        "error_mm": round((measured - planned) * 1000.0, 1),
        "duration_s": round(time.time() - t0, 2),
        "limit_s": limit,
        "steps": steps,
        "aborted": aborted is not None,
        "samples": samples,
        "zero_velocity": zero,
        "odom_probe": probe,
    }
    if aborted:
        result["error"] = aborted

    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


def skill_drive_stop(out_dir, args, lease):
    name = "drive_stop"
    out_dir = out_dir or "."
    os.makedirs(out_dir, exist_ok=True)
    zero = _zero(lease, reason="drive_stop")
    result = {
        "ok": bool(zero.get("sent")),
        "skill": name,
        "zero_velocity": zero,
    }
    if not zero.get("sent"):
        result["error"] = zero.get("error", "stop command failed")
    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


def skill_turn_angle(out_dir, args, lease):
    name = "turn_angle"
    try:
        angle, clamped = _num(args, "angle_deg", -15.0, 15.0)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    limit = _limit(name)
    out_dir = out_dir or "."
    os.makedirs(out_dir, exist_ok=True)

    rad = math.radians(abs(angle))
    duration = rad / TURN_RATE_RAD_S
    sign = 1.0 if angle >= 0 else -1.0
    t0 = time.time()
    commands = []
    steps = 0
    aborted = None
    error = None

    try:
        while True:
            elapsed = time.time() - t0
            if elapsed >= duration:
                break
            if elapsed > limit:
                aborted = "timeout after %.1fs" % limit
                break
            cmd = {"lin": 0.0, "ang": _r(sign * TURN_RATE_RAD_S, 3)}
            post("/api/drive", cmd, lease=lease)
            steps += 1
            commands.append({"t": round(time.time() - t0, 3), "cmd": cmd})
            time.sleep(min(TICK_S, max(0.0, duration - (time.time() - t0))))
    except Exception as exc:
        aborted = "exception: %r" % exc
        error = repr(exc)

    zero = _zero(lease, reason="turn_angle finish")

    status_after = None
    try:
        st = get_status()
        ch = st.get("chassis") or {}
        status_after = {"lin_x": ch.get("lin_x"), "ang_z": ch.get("ang_z"),
                        "odom_x": ch.get("odom_x"), "odom_y": ch.get("odom_y")}
    except Exception as exc:
        status_after = {"error": repr(exc)}

    result = {
        "ok": aborted is None and error is None,
        "skill": name,
        "requested_deg": _r(angle, 3),
        "planned_deg": _r(abs(angle), 3),
        "clamped": clamped,
        "rate_rad_s": TURN_RATE_RAD_S,
        "duration_s": round(time.time() - t0, 2),
        "planned_duration_s": round(duration, 3),
        "limit_s": limit,
        "steps": steps,
        "aborted": aborted is not None,
        "note": "open-loop, verify with markers",
        "commands": commands,
        "zero_velocity": zero,
        "status_after": status_after,
    }
    if aborted:
        result["error"] = aborted

    result["artifact"] = _save(out_dir, name + ".json", result)
    return result


MOTION = {
    "move_joint": skill_move_joint,
    "set_gripper": skill_set_gripper,
    "drive_distance": skill_drive_distance,
    "drive_stop": skill_drive_stop,
    "turn_angle": skill_turn_angle,
}
