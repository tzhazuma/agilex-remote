#!/usr/bin/env python3
"""Export kimi-harness run directories as a LeRobot v3-style dataset.

Read-only and offline: the run directories are never modified.  One run
directory becomes one episode.

    python tools/export_lerobot.py --src runs/ --out /tmp/lerobot_ds
    python tools/export_lerobot.py --selftest

What is exported (see research-D, borrowing #8):

* ``observation.state``  - joint angles before/after the run, taken from
  ``states.jsonl`` (``state_before`` / ``state_after``) and/or the receipt's
  ``result.state_before`` / ``result.state_after`` (the bridge writes
  ``compact_status`` there).  Left arm joints come first, then right.
* ``action``             - the shadow trajectory ``joints_deg`` from
  ``shadow_plan.jsonl`` (or the receipt's ``result.steps``).  The action
  space is joint targets in degrees, not Fast-RUA-style deltas, so it is
  labelled explicitly as ``joint_position_deg``.
* ``action_source``      - the skill that produced the run.
* ``observation.images.cam{0,2}`` - PNG frames found under
  ``step_NNNN/cam*.png``.  The field is omitted for runs with no images, and
  that is recorded in ``meta/info.json`` notes.

Layout::

    data/chunk-000/episode_000000.parquet   (or .jsonl when pyarrow is absent)
    videos/chunk-000/observation.images.cam2/episode_000000/frame_000000_step_0000.png
    meta/info.json
    meta/episodes.jsonl
    meta/tasks.jsonl

The official v3 format stores videos; this exporter copies PNG frames into
the ``videos/`` tree and declares ``encoding: png_frames`` inside the feature
info so downstream readers are not misled.
"""
import argparse
import json
import os
import re
import shutil
import struct
import sys
import zlib

FPS_DEFAULT = 10
ACTION_SPACE = "joint_position_deg"
FORMAT_V3 = "lerobot_v3"
FORMAT_V2_JSONL = "lerobot_v2_jsonl"

STATE_KEYS = ("state_before", "state_after", "state", "joints_deg", "joints")
_RESERVED_JSONL = {"states.jsonl", "actions.jsonl", "audit.jsonl"}


# ---------------------------------------------------------------- helpers
def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        pass
    return out


def _as_joints(value):
    """Normalise many state shapes to a flat joint vector (6 or 12 floats)."""
    if isinstance(value, dict):
        for key in STATE_KEYS:
            if key in value:
                got = _as_joints(value[key])
                if got:
                    return got
        arms = value.get("arms")
        if isinstance(arms, dict):
            vec = []
            for side in sorted(arms):
                arm = arms[side] or {}
                j = arm.get("joints_deg") if isinstance(arm, dict) else None
                if isinstance(j, list) and j:
                    vec.extend(float(x) for x in j)
            if len(vec) in (6, 12):
                return vec
        if isinstance(arms, list):
            vec = []
            for arm in sorted(arms, key=lambda a: str(a.get("side", ""))):
                j = arm.get("joints_deg")
                if isinstance(j, list) and j:
                    vec.extend(float(x) for x in j)
            if len(vec) in (6, 12):
                return vec
        for key in ("state_after", "state_before", "result"):
            if key in value:
                got = _as_joints(value[key])
                if got:
                    return got
        return None
    if isinstance(value, (list, tuple)) and len(value) in (6, 12):
        try:
            vec = [float(x) for x in value]
        except (TypeError, ValueError):
            return None
        return vec if all(x == x and abs(x) != float("inf") for x in vec) else None
    return None


def discover_runs(srcs):
    """Return (run_dirs, skipped_dirs) for files or parent directories."""
    runs, skipped = [], []
    for src in srcs:
        p = os.path.abspath(src)
        if os.path.isfile(p):
            if os.path.basename(p) in ("receipt.json", "states.jsonl"):
                p = os.path.dirname(p)
            else:
                skipped.append(p)
                continue
        if not os.path.isdir(p):
            skipped.append(p)
            continue
        if os.path.isfile(os.path.join(p, "receipt.json")) or \
                os.path.isfile(os.path.join(p, "states.jsonl")):
            runs.append(p)
            continue
        for name in sorted(os.listdir(p)):
            d = os.path.join(p, name)
            if os.path.isdir(d) and (
                    os.path.isfile(os.path.join(d, "receipt.json")) or
                    os.path.isfile(os.path.join(d, "states.jsonl"))):
                runs.append(d)
            elif os.path.isdir(d):
                skipped.append(d)
    seen, ordered = set(), []
    for d in runs:
        key = os.path.realpath(d)
        if key not in seen:
            seen.add(key)
            ordered.append(d)
    return ordered, skipped


# ------------------------------------------------------------- trajectory
def _trajectory_steps(run_dir, receipt):
    steps = ((receipt or {}).get("result") or {}).get("steps")
    if not isinstance(steps, list) or not steps:
        path = os.path.join(run_dir, "shadow_plan.jsonl")
        steps = _read_jsonl(path) if os.path.isfile(path) else []
        if not steps:
            for name in sorted(os.listdir(run_dir)):
                if not name.endswith(".jsonl") or name in _RESERVED_JSONL:
                    continue
                cand = _read_jsonl(os.path.join(run_dir, name))
                if any(_as_joints(r.get("joints_deg")) for r in cand):
                    steps = cand
                    break
    out = []
    for s in steps or []:
        if not isinstance(s, dict):
            continue
        joints = _as_joints(s.get("joints_deg"))
        if not joints and not (float(s.get("duration_s") or 0.0) > 0 and
                               str(s.get("name") or s.get("t") or "") == "hold"):
            continue
        out.append({
            "name": str(s.get("name") or s.get("t") or "step"),
            "joints_deg": joints,
            "duration_s": float(s.get("duration_s") or 0.0),
        })
    return out


def _state_samples(run_dir, receipt, states):
    samples = []
    for rec in states:
        for key in ("state_before", "state_after", "state", "joints_deg", "result"):
            if key in rec:
                got = _as_joints(rec[key])
                if got:
                    samples.append(got)
                    break
    res = (receipt or {}).get("result") or {}
    for key in ("state_before", "state_after", "state"):
        got = _as_joints(res.get(key))
        if got:
            samples.append(got)
    for name in ("state_before.json", "state_after.json"):
        path = os.path.join(run_dir, name)
        if os.path.isfile(path):
            got = _as_joints(_load_json(path))
            if got:
                samples.append(got)
    deduped = []
    for s in samples:
        if not deduped or deduped[-1] != s:
            deduped.append(s)
    return deduped


def _interpolate(a, b, t):
    if len(a) != len(b):
        return list(a)
    return [x + (y - x) * t for x, y in zip(a, b)]


def _align_states(samples, n):
    if n <= 0:
        return []
    if not samples:
        return [None] * n
    if len(samples) == 1:
        return [list(samples[0]) for _ in range(n)]
    if len(samples) == 2:
        out = []
        for i in range(n):
            t = 0.0 if n == 1 else i / float(n - 1)
            out.append(_interpolate(samples[0], samples[1], t))
        return out
    out = []
    for i in range(n):
        idx = int(round(i * (len(samples) - 1) / float(n - 1))) if n > 1 else 0
        out.append(list(samples[idx]))
    return out


# ----------------------------------------------------------------- images
def collect_images(run_dir):
    """Return {camera: [(step_idx, path), ...]} from step_NNNN/cam*.png."""
    cams = {}
    for name in sorted(os.listdir(run_dir)):
        m = re.match(r"step_(\d+)$", name)
        d = os.path.join(run_dir, name)
        if not m or not os.path.isdir(d):
            continue
        step_idx = int(m.group(1))
        for fname in sorted(os.listdir(d)):
            if not fname.lower().endswith(".png"):
                continue
            stem = os.path.splitext(fname)[0]
            cm = re.search(r"cam[_]?(\d+)", stem, re.I)
            cam = "cam" + cm.group(1) if cm else stem
            cams.setdefault(cam, []).append((step_idx, os.path.join(d, fname)))
    return cams


def png_size(path):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
            if 0 < w < 100000 and 0 < h < 100000:
                return int(w), int(h)
    except OSError:
        pass
    return None


def _nearest(items, i, n):
    if not items:
        return None
    if n <= 1 or len(items) == 1:
        return items[0]
    idx = int(round(i * (len(items) - 1) / float(n - 1)))
    return items[max(0, min(idx, len(items) - 1))]


# ---------------------------------------------------------------- episodes
def load_episode(run_dir):
    receipt = _load_json(os.path.join(run_dir, "receipt.json")) or {}
    states_path = os.path.join(run_dir, "states.jsonl")
    states = _read_jsonl(states_path) if os.path.isfile(states_path) else []
    steps = _trajectory_steps(run_dir, receipt)
    samples = _state_samples(run_dir, receipt, states)
    images = collect_images(run_dir)
    skill = receipt.get("skill")
    if not skill and states:
        cmd = states[0].get("command") or {}
        if isinstance(cmd, dict):
            skill = cmd.get("skill")
    action_source = str(skill or "unknown")
    notes = []
    if not images:
        notes.append("no step_NNNN/*.png images; observation.images omitted")
    if not samples:
        notes.append("no /state joint angles found; observation.state written empty")
    if not steps:
        notes.append("no shadow trajectory joints found; action repeats state")
    return {
        "run_dir": run_dir,
        "run_id": receipt.get("run_id") or os.path.basename(run_dir),
        "receipt": receipt,
        "states": states,
        "steps": steps,
        "state_samples": samples,
        "images": images,
        "action_source": action_source,
        "notes": notes,
    }


def _frames(ep, fps):
    steps = ep["steps"]
    if steps:
        actions = []
        last = None
        for s in steps:
            if s.get("joints_deg"):
                last = list(s["joints_deg"])
            reps = 1
            dur = float(s.get("duration_s") or 0.0)
            if dur > 0:
                reps = max(1, int(round(dur * fps)))
            for _ in range(reps):
                actions.append(list(last) if last else None)
        if not any(a for a in actions):
            actions = [None] * max(1, len(ep["state_samples"]))
    else:
        actions = [None] * max(1, len(ep["state_samples"]))
    n = len(actions)
    states = _align_states(ep["state_samples"], n)
    return n, actions, states


def _dest_images(ep, out_dir, episode_index):
    """Copy the run's PNG frames under videos/ and return per-camera dests."""
    dests = {}
    for cam, items in sorted(ep["images"].items()):
        rel_dir = os.path.join("videos", "chunk-000",
                               "observation.images." + cam,
                               "episode_%06d" % episode_index)
        abs_dir = os.path.join(out_dir, rel_dir)
        os.makedirs(abs_dir, exist_ok=True)
        copied = []
        for ord_, (step_idx, src) in enumerate(items):
            fname = "frame_%06d_step_%04d.png" % (ord_, step_idx)
            shutil.copyfile(src, os.path.join(abs_dir, fname))
            copied.append(os.path.join(rel_dir, fname).replace("\\", "/"))
        dests[cam] = copied
    return dests


# ------------------------------------------------------------------ write
def _write_parquet(path, frames, cams):
    import pyarrow as pa
    import pyarrow.parquet as pq
    cols = {
        "frame_index": [f["frame_index"] for f in frames],
        "episode_index": [f["episode_index"] for f in frames],
        "timestamp": [f["timestamp"] for f in frames],
        "observation.state": [f["observation.state"] for f in frames],
        "action": [f["action"] for f in frames],
        "action_space": [f["action_space"] for f in frames],
        "action_source": [f["action_source"] for f in frames],
    }
    for cam in cams:
        cols["observation.images." + cam] = [f["images"].get(cam) for f in frames]
    fields = [
        pa.field("frame_index", pa.int64()),
        pa.field("episode_index", pa.int64()),
        pa.field("timestamp", pa.float32()),
        pa.field("observation.state", pa.list_(pa.float32())),
        pa.field("action", pa.list_(pa.float32())),
        pa.field("action_space", pa.string()),
        pa.field("action_source", pa.string()),
    ]
    for cam in cams:
        fields.append(pa.field("observation.images." + cam, pa.string()))
    table = pa.Table.from_pydict(cols, schema=pa.schema(fields))
    pq.write_table(table, path)


def _write_jsonl(path, frames):
    with open(path, "w", encoding="utf-8") as f:
        for fr in frames:
            row = {k: v for k, v in fr.items() if k != "images"}
            for cam, p in (fr.get("images") or {}).items():
                row["observation.images." + cam] = p
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _state_names(dim):
    if dim == 12:
        return ["left.joint%d" % i for i in range(1, 7)] + \
               ["right.joint%d" % i for i in range(1, 7)]
    if dim == 6:
        return ["joint%d" % i for i in range(1, 7)]
    return ["state%d" % i for i in range(dim)]


def export(srcs, out_dir, fps=FPS_DEFAULT):
    runs, skipped = discover_runs(srcs)
    if not runs:
        return {"ok": False, "error": "no run directories found", "skipped": skipped}

    try:
        import pyarrow  # noqa: F401
        have_parquet = True
    except Exception:
        have_parquet = False
    fmt = FORMAT_V3 if have_parquet else FORMAT_V2_JSONL

    os.makedirs(os.path.join(out_dir, "data", "chunk-000"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "videos", "chunk-000"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "meta"), exist_ok=True)

    episodes = []
    all_cams = set()
    max_state_dim = 0
    max_action_dim = 0
    notes = []

    for idx, run_dir in enumerate(runs):
        ep = load_episode(run_dir)
        n, actions, states = _frames(ep, fps)
        dests = _dest_images(ep, out_dir, idx)
        all_cams.update(dests)
        max_state_dim = max([max_state_dim] + [len(s) for s in states if s])
        max_action_dim = max([max_action_dim] + [len(a) for a in actions if a])

        frames = []
        for i in range(n):
            state = states[i] if i < len(states) else None
            action = actions[i] if i < len(actions) else None
            images = {cam: _nearest(paths, i, n) for cam, paths in dests.items()}
            frames.append({
                "frame_index": i,
                "episode_index": idx,
                "timestamp": round(i / float(fps), 6) if fps else 0.0,
                "observation.state": state,
                "action": action,
                "action_space": ACTION_SPACE,
                "action_source": ep["action_source"],
                "images": images,
            })

        rel = os.path.join("data", "chunk-000",
                           "episode_%06d.%s" % (idx, "parquet" if have_parquet else "jsonl"))
        abs_data = os.path.join(out_dir, rel)
        if have_parquet:
            _write_parquet(abs_data, frames, sorted(dests))
        else:
            _write_jsonl(abs_data, frames)

        episodes.append({
            "episode_index": idx,
            "length": n,
            "run_id": ep["run_id"],
            "skill": ep["action_source"],
            "action_source": ep["action_source"],
            "action_space": ACTION_SPACE,
            "data_path": rel.replace("\\", "/"),
            "image_cameras": sorted(dests),
            "image_frames": {cam: len(v) for cam, v in sorted(dests.items())},
            "steps": len(ep["steps"]),
            "states_samples": len(ep["state_samples"]),
            "notes": ep["notes"],
        })
        notes.extend("%s: %s" % (ep["run_id"], n_) for n_ in ep["notes"])

    # Pad state/action vectors to stable dataset dimensions.
    if max_state_dim or max_action_dim:
        _pad_episode_vectors(out_dir, episodes, max_state_dim, max_action_dim or 6,
                             have_parquet, sorted(all_cams))

    features = {
        "observation.state": {
            "dtype": "float32", "shape": [max_state_dim],
            "names": _state_names(max_state_dim),
        },
        "action": {
            "dtype": "float32", "shape": [max_action_dim or 6],
            "names": ["joint%d" % i for i in range(1, (max_action_dim or 6) + 1)],
        },
        "action_space": {"dtype": "string", "shape": [1], "names": None},
        "action_source": {"dtype": "string", "shape": [1], "names": None},
        "timestamp": {"dtype": "float32", "shape": [1], "names": None},
        "frame_index": {"dtype": "int64", "shape": [1], "names": None},
        "episode_index": {"dtype": "int64", "shape": [1], "names": None},
    }
    for cam in sorted(all_cams):
        sample = None
        for ep in episodes:
            if cam in ep["image_cameras"]:
                d = os.path.join(out_dir, "videos", "chunk-000",
                                 "observation.images." + cam,
                                 "episode_%06d" % ep["episode_index"])
                for fname in sorted(os.listdir(d)):
                    sample = png_size(os.path.join(d, fname))
                    if sample:
                        break
                if sample:
                    break
        w, h = sample or (640, 480)
        features["observation.images." + cam] = {
            "dtype": "video", "shape": [3, h, w],
            "names": ["channels", "height", "width"],
            "info": {"encoding": "png_frames", "path_template":
                     "videos/chunk-000/observation.images.%s/episode_{episode_index:06d}/frame_{frame_index:06d}*.png" % cam},
        }

    total_frames = sum(e["length"] for e in episodes)
    info = {
        "format": fmt,
        "format_version": "v3.0" if have_parquet else "v2-jsonl-fallback",
        "codebase_version": "v3.0",
        "robot_type": "piper_dual_arm",
        "fps": fps,
        "total_episodes": len(episodes),
        "total_frames": total_frames,
        "chunks_size": 1000,
        "data_path": "data/chunk-000/episode_{episode_index:06d}.%s" %
                     ("parquet" if have_parquet else "jsonl"),
        "video_path": "videos/chunk-000/observation.images.{camera}/episode_{episode_index:06d}/frame_{frame_index:06d}*.png",
        "action_space": ACTION_SPACE,
        "action_source_mode": "per-episode skill name (see action_source column)",
        "observation_state_source": "states.jsonl state_before/state_after + receipt.result.state_*",
        "features": features,
        "degraded": [] if have_parquet else ["parquet unavailable; data written as JSONL"],
        "image_encoding": "png_frames (no video encoder in this offline export)",
        "exported_from": [os.path.abspath(p) for p in srcs],
        "skipped_sources": skipped,
        "notes": notes,
        "read_only": True,
        "synthetic_actions": False,
    }
    with open(os.path.join(out_dir, "meta", "info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)

    with open(os.path.join(out_dir, "meta", "episodes.jsonl"), "w", encoding="utf-8") as f:
        for ep in episodes:
            f.write(json.dumps(ep, ensure_ascii=False) + "\n")

    with open(os.path.join(out_dir, "meta", "tasks.jsonl"), "w", encoding="utf-8") as f:
        for t_idx, ep in enumerate(episodes):
            f.write(json.dumps({"task_index": t_idx, "task": ep["skill"]},
                               ensure_ascii=False) + "\n")

    return {
        "ok": True,
        "out": os.path.abspath(out_dir),
        "format": fmt,
        "episodes": len(episodes),
        "frames": total_frames,
        "cameras": sorted(all_cams),
        "state_dim": max_state_dim,
        "action_space": ACTION_SPACE,
        "skipped": skipped,
        "notes": notes,
    }


def _pad_episode_vectors(out_dir, episodes, state_dim, action_dim,
                         have_parquet, cams):
    """Rewrite data files so every vector reaches its dataset dimension."""
    if not have_parquet:
        for ep in episodes:
            path = os.path.join(out_dir, ep["data_path"].replace("/", os.sep))
            rows = _read_jsonl(path)
            for row in rows:
                for key, dim in (("observation.state", state_dim), ("action", action_dim)):
                    v = row.get(key)
                    if isinstance(v, list) and dim and len(v) < dim:
                        row[key] = v + [0.0] * (dim - len(v))
            _write_jsonl(path, rows)
        return
    import pyarrow.parquet as pq
    for ep in episodes:
        path = os.path.join(out_dir, ep["data_path"].replace("/", os.sep))
        table = pq.read_table(path)
        cols = table.to_pydict()

        def pad(values, dim):
            if not dim:
                return values
            return [(v + [0.0] * (dim - len(v))) if isinstance(v, list) and len(v) < dim
                    else v for v in values]

        cols["observation.state"] = pad(cols["observation.state"], state_dim)
        cols["action"] = pad(cols["action"], action_dim)
        _write_parquet(path, [
            {"frame_index": fi, "episode_index": ei, "timestamp": ts,
             "observation.state": st, "action": ac,
             "action_space": aps, "action_source": src,
             "images": {cam: cols["observation.images." + cam][i]
                        for cam in cams if "observation.images." + cam in cols}}
            for i, (fi, ei, ts, st, ac, aps, src) in enumerate(zip(
                cols["frame_index"], cols["episode_index"], cols["timestamp"],
                cols["observation.state"], cols["action"],
                cols["action_space"], cols["action_source"]))
        ], cams)


# ------------------------------------------------------------------ selftest
def _write_1x1_png(path, rgb=(200, 30, 30)):
    raw = b"\x00" + bytes(rgb)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
           chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)


def make_fake_run(root, run_id="20261208T000000-selftest"):
    run = os.path.join(root, run_id)
    os.makedirs(os.path.join(run, "step_0000"), exist_ok=True)
    _write_1x1_png(os.path.join(run, "step_0000", "cam2.png"))
    home = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]
    point = [3.0, 1.5, -9.0, -84.0, 9.0, 12.0]
    receipt = {
        "run_id": run_id, "proposal_id": "p_selftest", "skill": "shadow_plan",
        "args": {"arm": "left"}, "motion": False, "duration_s": 0.2,
        "result_ok": True,
        "result": {
            "ok": True, "arm": "left", "motion_performed": False,
            "steps": [
                {"name": "guard", "joints_deg": home, "note": "home"},
                {"name": "point", "joints_deg": point, "note": "aim"},
                {"name": "hold", "duration_s": 0.2, "note": "hold"},
                {"name": "return", "joints_deg": home, "note": "home"},
            ],
            "state_after": {"arms": {"left": {"joints_deg": point},
                                     "right": {"joints_deg": home}}},
        },
        "controller": "selftest", "version": "0",
    }
    with open(os.path.join(run, "receipt.json"), "w", encoding="utf-8") as f:
        json.dump(receipt, f, ensure_ascii=False, indent=2)
    with open(os.path.join(run, "states.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"step_idx": 0, "command": {"skill": "shadow_plan"},
                            "state_before": {"arms": {
                                "left": {"joints_deg": home},
                                "right": {"joints_deg": home}}},
                            "result_ok": True}, ensure_ascii=False) + "\n")
    return run


def selftest():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="lerobot-selftest-")
    try:
        src = os.path.join(tmp, "runs")
        run = make_fake_run(src)
        out = os.path.join(tmp, "ds")
        summary = export([src], out)
        problems = []
        if not summary.get("ok"):
            problems.append("export failed: %r" % summary)
        info = _load_json(os.path.join(out, "meta", "info.json")) or {}
        if info.get("fps") != FPS_DEFAULT:
            problems.append("fps != 10")
        if info.get("action_space") != ACTION_SPACE:
            problems.append("action_space missing")
        fmt = info.get("format")
        data_ext = "parquet" if fmt == FORMAT_V3 else "jsonl"
        data_path = os.path.join(out, "data", "chunk-000", "episode_000000." + data_ext)
        if not os.path.isfile(data_path):
            problems.append("missing %s" % data_path)
        if "observation.images.cam2" not in (info.get("features") or {}):
            problems.append("cam2 feature missing")
        eps = _read_jsonl(os.path.join(out, "meta", "episodes.jsonl"))
        if not eps or eps[0].get("run_id") != os.path.basename(run):
            problems.append("episode metadata wrong")
        if fmt == FORMAT_V3:
            import pyarrow.parquet as pq
            rows = pq.read_table(data_path).to_pydict()
            if not rows.get("action") or rows["action_source"][0] != "shadow_plan":
                problems.append("action/action_source wrong")
        result = {"ok": not problems, "problems": problems,
                  "summary": summary, "out": out}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not problems else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--src", nargs="+", help="run directory, or a directory of run dirs")
    p.add_argument("--out", help="output dataset directory")
    p.add_argument("--fps", type=int, default=FPS_DEFAULT)
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.src or not a.out:
        p.error("--src and --out are required (or use --selftest)")
    try:
        summary = export(a.src, a.out, fps=a.fps)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": repr(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
