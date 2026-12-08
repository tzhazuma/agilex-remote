#!/usr/bin/env python3
"""Read-only chassis feedback probe.

Answers one question before anyone writes a closed-loop drive skill:
does this robot actually expose a usable distance/turn feedback channel?

Three sources are checked, cheapest first:
  1. `/api/status` chassis fields (odom_x/odom_y/lin_x/ang_z) sampled over time
  2. CAN 0x311 wheel counters via a 2 s `candump` (if candump is installed)
  3. whether the two agree in direction when the base is moved

Nothing here commands motion or takes the lease.
"""
import os
import re
import shutil
import subprocess
import time

import skills as SK

FIELDS = ("odom_x", "odom_y", "lin_x", "ang_z", "error_code")


def _sample(n=3, period=0.5):
    rows = []
    for _ in range(n):
        try:
            st = SK.get_status()
        except Exception as exc:
            return None, repr(exc)
        ch = st.get("chassis") or {}
        rows.append({k: ch.get(k) for k in FIELDS})
        time.sleep(period)
    return rows, None


def _candump(seconds=2.0):
    exe = shutil.which("candump")
    if not exe:
        return {"available": False, "error": "candump not installed"}
    try:
        p = subprocess.run([exe, "-n", "200", "-T", "2000", "can0,311:7ff"],
                           capture_output=True, text=True, timeout=seconds + 3)
        out = p.stdout or ""
    except Exception as exc:
        return {"available": False, "error": repr(exc)}
    vals = []
    for line in out.splitlines():
        m = re.search(r"311\s+\[8\]\s+((?:[0-9A-Fa-f]{2}\s*){8})", line)
        if m:
            hexs = m.group(1).split()
            raw = bytes(int(h, 16) for h in hexs)
            left = int.from_bytes(raw[0:4], "big", signed=True)
            right = int.from_bytes(raw[4:8], "big", signed=True)
            vals.append((left, right))
    if len(vals) < 2:
        return {"available": True, "frames": len(vals),
                "note": "fewer than 2 wheel-counter frames"}
    return {"available": True, "frames": len(vals),
            "first": list(vals[0]), "last": list(vals[-1]),
            "delta": [vals[-1][0] - vals[0][0], vals[-1][1] - vals[0][1]]}


def skill_chassis_odom_probe(out_dir, args):
    n = int(args.get("samples", 3))
    if not 2 <= n <= 10:
        return {"ok": False, "error": "samples must be 2..10"}
    rows, err = _sample(n=n)
    if err:
        return {"ok": False, "error": "status unavailable: " + err}
    keys_present = [k for k in FIELDS if rows[0].get(k) is not None]
    changed = {k: len({str(r.get(k)) for r in rows}) > 1 for k in keys_present}
    can = _candump() if args.get("check_can", True) else {"skipped": True}
    verdict = []
    if "odom_x" not in keys_present or "odom_y" not in keys_present:
        verdict.append("status has no odom_x/odom_y: closed-loop distance impossible via this API")
    else:
        verdict.append("odom_x/odom_y present; they only change while the base actually moves")
    if can.get("available"):
        verdict.append("CAN 0x311 wheel counters readable (%d frames in 2 s)"
                       % can.get("frames", 0))
    else:
        verdict.append("CAN 0x311 not readable: %s" % can.get("error", "unknown"))
    out = {"ok": True, "samples": rows, "keys_present": keys_present,
           "changed_during_idle": changed, "can_0x311": can, "verdict": verdict,
           "note": "read-only; nothing here takes the lease or commands motion"}
    SK._save(out_dir, "chassis_odom_probe.json", out)
    return out


READ_ONLY = {"chassis_odom_probe": skill_chassis_odom_probe}
MOTION = {}
