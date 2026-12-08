#!/usr/bin/env python3
"""Zero-motion replay of a ``shadow_plan`` trajectory against Piper FK.

The trajectory is the JSONL produced by the ``shadow_plan`` skill
(``guard -> point -> hold -> return``).  Replay never talks to the robot and
never takes the control lease: it only re-runs forward kinematics locally and
diffs the recomputed end-effector poses against the plan's expected poses.

Expected poses are resolved in this order, per record:

1. an explicit pose in the record (``expect_pose``, ``expected_tip_pose``,
   ``expect.pose`` or ``target``);
2. the same record in ``--ref <trajectory.jsonl>`` (matched by name, else by
   index), recomputed with FK;
3. the plan's anchors: ``guard``/``return`` -> guard pose, ``point``/``hold``
   -> point pose;
4. for unlabelled samples between the anchors, a Cartesian straight-line
   interpolation between guard and point (and point -> guard after ``point``).

That last rule is what makes a Cartesian-straight plan diff to ~0 and a
perturbed joint sample diff measurably.

    python tools/replay_shadow.py --trajectory runs/<id>/shadow_plan.jsonl \
        --report runs/<id>/shadow_replay.json
    python tools/replay_shadow.py --selftest

``--shadow`` is accepted for compatibility; this tool is always shadow mode.
"""
import argparse
import json
import math
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIN_DIR = os.path.join(ROOT, "assets", "kinematics")
URDF = os.path.join(KIN_DIR, "piper_description.urdf")
if KIN_DIR not in sys.path:
    sys.path.insert(0, KIN_DIR)

from piper_kinematics import PiperKinematics, Rejected, rotation, rotation_log  # noqa: E402

TOL_MM_DEFAULT = 5.0
TOL_DEG_DEFAULT = 1.0


# ---------------------------------------------------------------- input
def _read_jsonl(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
    return out


def _trajectory_path(path):
    if os.path.isdir(path):
        cand = os.path.join(path, "shadow_plan.jsonl")
        if os.path.isfile(cand):
            return cand
        raise FileNotFoundError("no shadow_plan.jsonl in %s" % path)
    return path


# ---------------------------------------------------------------- poses
def _matrix_from_quat(q):
    w, x, y, z = [float(v) for v in q]
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n < 1e-12:
        raise Rejected("zero quaternion")
    w, x, y, z = w / n, x / n, y / n, z / n
    return [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]


def parse_pose(value):
    """Return (position[3], rotation[3][3]) from a pose-ish value."""
    if isinstance(value, dict):
        if "position" in value and "rotation_matrix" in value:
            return ([float(v) for v in value["position"]],
                    [[float(x) for x in row] for row in value["rotation_matrix"]])
        if "position" in value and "quaternion_wxyz" in value:
            return ([float(v) for v in value["position"]],
                    _matrix_from_quat(value["quaternion_wxyz"]))
        for key in ("pose", "tip_pose", "expected_tip_pose", "target"):
            if key in value:
                try:
                    return parse_pose(value[key])
                except (ValueError, TypeError, KeyError):
                    continue
        if "x" in value:
            return ([float(value["x"]), float(value["y"]), float(value["z"])],
                    [[float(x) for x in row] for row in value["rotation_matrix"]])
    if isinstance(value, list):
        if len(value) == 7 and isinstance(value[3], (int, float)):
            return ([float(v) for v in value[:3]], _matrix_from_quat(value[3:7]))
        if len(value) == 4 and all(isinstance(row, list) and len(row) == 4 for row in value):
            return ([float(row[3]) for row in value], [[float(x) for x in row[:3]] for row in value[:3]])
        if len(value) == 3:
            raise Rejected("3-element pose has no orientation")
    raise Rejected("cannot parse pose")


def _explicit_pose(rec):
    for key in ("expect_pose", "expected_tip_pose", "expect", "target"):
        if key in rec:
            try:
                return parse_pose(rec[key])
            except (ValueError, TypeError, KeyError, Rejected):
                continue
    return None


def mat_interp(r0, r1, t):
    r0 = np.asarray(r0, dtype=float)
    r1 = np.asarray(r1, dtype=float)
    delta = r1 @ r0.T
    vec = rotation_log(delta)
    angle = float((vec ** 2).sum() ** 0.5)
    if angle < 1e-12:
        return r0.copy()
    return rotation(vec / angle, angle * t) @ r0


def pose_diff(expected, actual):
    pos_e, rot_e = expected
    pos_a, rot_a = actual
    rot_e = np.asarray(rot_e, dtype=float)
    rot_a = np.asarray(rot_a, dtype=float)
    dp = float(sum((float(a) - float(b)) ** 2 for a, b in zip(pos_a, pos_e)) ** 0.5)
    angle = float((rotation_log(rot_e.T @ rot_a) ** 2).sum() ** 0.5)
    return dp, math.degrees(angle)


# ---------------------------------------------------------------- replay
def replay(trajectory, ref=None, tol_mm=TOL_MM_DEFAULT, tol_deg=TOL_DEG_DEFAULT,
           urdf=URDF):
    """Recompute FK for every joint-bearing record and diff against expectations."""
    path = _trajectory_path(trajectory)
    records = _read_jsonl(path)
    if not records:
        return {"ok": False, "error": "empty trajectory", "trajectory": path}

    ref_path = _trajectory_path(ref) if ref else None
    ref_records = _read_jsonl(ref_path) if ref_path else []
    kin = PiperKinematics(urdf)

    fk_cache, skipped = [], []
    for i, rec in enumerate(records):
        joints = rec.get("joints_deg")
        if not isinstance(joints, list) or len(joints) != 6:
            skipped.append({"index": i, "name": rec.get("t") or rec.get("name")})
            fk_cache.append(None)
            continue
        try:
            transform = kin.fk([math.radians(float(x)) for x in joints], unit="rad")
        except (ValueError, Rejected) as exc:
            return {"ok": False, "error": "FK failed at record %d: %s" % (i, exc),
                    "trajectory": path}
        fk_cache.append((transform[:3, 3].tolist(),
                         [[float(x) for x in row] for row in transform[:3, :3]]))

    def name_of(rec, i):
        return str(rec.get("t") or rec.get("name") or "step_%d" % i)

    names = [name_of(r, i) for i, r in enumerate(records)]

    def first_name(target):
        try:
            return names.index(target)
        except ValueError:
            return None

    guard_i = first_name("guard")
    point_i = first_name("point")
    if guard_i is None:
        guard_i = 0
    if point_i is None:
        point_i = len(records) - 1
    if point_i < guard_i:
        guard_i, point_i = point_i, guard_i
    guard_pose = fk_cache[guard_i]
    point_pose = fk_cache[point_i]
    if guard_pose is None or point_pose is None:
        return {"ok": False, "error": "guard/point anchors need joints_deg",
                "trajectory": path}
    return_i = first_name("return")
    if return_i is None:
        return_i = len(records) - 1

    ref_by_name = {}
    for r in ref_records:
        ref_by_name.setdefault(name_of(r, 0), r)

    steps = []
    for i, rec in enumerate(records):
        if fk_cache[i] is None:
            continue
        name = names[i]
        expected, source = None, None
        explicit = _explicit_pose(rec)
        if explicit is not None:
            expected, source = explicit, "explicit"
        elif ref_records and i < len(ref_records):
            rj = ref_records[i].get("joints_deg")
            if isinstance(rj, list) and len(rj) == 6:
                transform = kin.fk([math.radians(float(x)) for x in rj], unit="rad")
                expected = (transform[:3, 3].tolist(),
                            [[float(x) for x in row] for row in transform[:3, :3]])
                source = "ref"
        elif ref_by_name.get(name):
            rj = ref_by_name[name].get("joints_deg")
            if isinstance(rj, list) and len(rj) == 6:
                transform = kin.fk([math.radians(float(x)) for x in rj], unit="rad")
                expected = (transform[:3, 3].tolist(),
                            [[float(x) for x in row] for row in transform[:3, :3]])
                source = "ref"
        if expected is None:
            if name in ("guard", "return") or i == guard_i:
                expected, source = guard_pose, "anchor.guard"
            elif name in ("point", "hold") or i == point_i:
                expected, source = point_pose, "anchor.point"
            elif i < point_i:
                span = max(1, point_i - guard_i)
                t = (i - guard_i) / float(span)
                expected = ([a + (b - a) * t for a, b in zip(guard_pose[0], point_pose[0])],
                            mat_interp(guard_pose[1], point_pose[1], t))
                source = "interpolated.guard_point"
            else:
                span = max(1, return_i - point_i)
                t = (i - point_i) / float(span)
                t = min(1.0, max(0.0, t))
                expected = ([a + (b - a) * t for a, b in zip(point_pose[0], guard_pose[0])],
                            mat_interp(point_pose[1], guard_pose[1], t))
                source = "interpolated.point_return"
        dp, da = pose_diff(expected, fk_cache[i])
        steps.append({
            "index": i,
            "name": name,
            "expected_source": source,
            "position_error_m": round(dp, 6),
            "position_error_mm": round(dp * 1000.0, 3),
            "orientation_error_deg": round(da, 4),
            "actual_tip_pose": {"position": [round(v, 6) for v in fk_cache[i][0]],
                                "rotation_matrix": fk_cache[i][1]},
        })

    max_p = max((s["position_error_m"] for s in steps), default=0.0)
    max_a = max((s["orientation_error_deg"] for s in steps), default=0.0)
    within = bool(steps) and max_p <= tol_mm / 1000.0 and max_a <= tol_deg

    report = {
        "ok": True,
        "shadow": True,
        "motion_performed": False,
        "trajectory": os.path.abspath(path),
        "reference": os.path.abspath(ref_path) if ref_path else None,
        "arm": next((r.get("arm") for r in records if r.get("arm")), None),
        "records": len(records),
        "checked": len(steps),
        "skipped": skipped,
        "anchors": {"guard_index": guard_i, "point_index": point_i,
                    "return_index": return_i},
        "tolerance": {"position_mm": tol_mm, "orientation_deg": tol_deg},
        "within_tolerance": within,
        "max_position_error_m": round(max_p, 6),
        "max_position_error_mm": round(max_p * 1000.0, 3),
        "max_orientation_error_deg": round(max_a, 4),
        "steps": steps,
        "note": "zero-motion geometric replay; no robot command or lease was used",
    }
    if skipped:
        report["note"] += " (%d record(s) without joints_deg skipped)" % len(skipped)
    return report


# ---------------------------------------------------------------- selftest
def _build_line_trajectory(kin, path, perturb_frac=None):
    """Write a Cartesian-straight guard->point trajectory using IK samples."""
    guard_deg = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]
    point_deg = [10.0, 8.0, -12.0, -85.0, 9.0, 12.0]
    t0 = kin.fk([math.radians(v) for v in guard_deg], unit="rad")
    t1 = kin.fk([math.radians(v) for v in point_deg], unit="rad")
    p0, p1 = t0[:3, 3], t1[:3, 3]
    r0, r1 = t0[:3, :3], t1[:3, :3]
    seed = [math.radians(v) for v in guard_deg]
    samples = []
    for k in range(1, 6):
        t = k / 6.0
        pos = p0 + (p1 - p0) * t
        rot = mat_interp(r0, r1, t)
        res = kin.ik({"scope": "single_piper_arm", "frame": "base_link", "tip": "link6",
                      "length_unit": "m", "angle_unit": "rad",
                      "position": pos.tolist(), "rotation_matrix": rot.tolist()},
                     seed)
        seed = res["joints_rad"]
        samples.append([math.degrees(v) for v in res["joints_rad"]])
    if perturb_frac is not None:
        idx = int(round(perturb_frac * (len(samples) - 1)))
        samples[idx] = list(samples[idx])
        samples[idx][0] += 3.0
    recs = [{"t": "guard", "arm": "left", "joints_deg": guard_deg}]
    recs += [{"t": "s%d" % (i + 1), "arm": "left", "joints_deg": s}
             for i, s in enumerate(samples)]
    recs += [{"t": "point", "arm": "left", "joints_deg": point_deg},
             {"t": "hold", "arm": "left", "duration_s": 0.5, "joints_deg": point_deg},
             {"t": "return", "arm": "left", "joints_deg": guard_deg}]
    with open(path, "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r) + "\n")
    return path


def selftest():
    import tempfile
    kin = PiperKinematics(URDF)
    tmp = tempfile.mkdtemp(prefix="replay-selftest-")
    try:
        straight = _build_line_trajectory(kin, os.path.join(tmp, "straight.jsonl"))
        perturbed = _build_line_trajectory(kin, os.path.join(tmp, "perturbed.jsonl"),
                                           perturb_frac=0.5)
        good = replay(straight)
        bad = replay(perturbed)
        problems = []
        if not good["within_tolerance"]:
            problems.append("straight line diff too large: %.2f mm / %.2f deg" % (
                good["max_position_error_mm"], good["max_orientation_error_deg"]))
        if bad["within_tolerance"] or bad["max_position_error_mm"] <= good["max_position_error_mm"]:
            problems.append("perturbed line was not detected")
        result = {
            "ok": not problems,
            "problems": problems,
            "straight": {"max_position_error_mm": good["max_position_error_mm"],
                         "max_orientation_error_deg": good["max_orientation_error_deg"],
                         "within_tolerance": good["within_tolerance"]},
            "perturbed": {"max_position_error_mm": bad["max_position_error_mm"],
                          "max_orientation_error_deg": bad["max_orientation_error_deg"],
                          "within_tolerance": bad["within_tolerance"]},
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not problems else 1
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--trajectory", help="shadow_plan.jsonl or the run directory")
    p.add_argument("--ref", help="reference trajectory for per-record diff")
    p.add_argument("--report", help="write the JSON report here")
    p.add_argument("--tol-mm", type=float, default=TOL_MM_DEFAULT)
    p.add_argument("--tol-deg", type=float, default=TOL_DEG_DEFAULT)
    p.add_argument("--shadow", action="store_true",
                   help="accepted for compatibility; replay is always zero-motion")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.trajectory:
        p.error("--trajectory is required (or use --selftest)")
    try:
        report = replay(a.trajectory, ref=a.ref, tol_mm=a.tol_mm, tol_deg=a.tol_deg)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": repr(exc)}, ensure_ascii=False))
        return 1
    if a.report:
        with open(a.report, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") and report.get("within_tolerance") else 1


if __name__ == "__main__":
    sys.exit(main())
