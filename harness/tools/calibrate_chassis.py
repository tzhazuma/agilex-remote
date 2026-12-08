#!/usr/bin/env python3
"""Calibrate the 0x311 wheel counters against a timed straight drive.

Runs one open-loop pulse at a known speed for a known time, then derives
counts/m from the nominal distance. Writes chassis_calib.json next to the skills.
"""
import json
import os
import re
import subprocess
import time
import urllib.request

API = "http://127.0.0.1:8765"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CTRL = "kimi-chassis-calib"
SPEED = 0.05
DURATION = 4.0


def req(method, path, body=None, lease=None, timeout=8):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    if lease:
        r.add_header("X-Control-Lease", lease)
    with OP.open(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def counts(n=40):
    try:
        out = subprocess.run(["candump", "-n", str(n), "any,311:7ff"],
                             capture_output=True, text=True, timeout=6).stdout
    except Exception:
        return None
    vals = []
    for line in out.splitlines():
        m = re.search(r"311\s+\[8\]\s+((?:[0-9A-Fa-f]{2}\s*){8})", line)
        if not m:
            continue
        raw = bytes(int(h, 16) for h in m.group(1).split())
        vals.append((int.from_bytes(raw[0:4], "big", signed=True),
                     int.from_bytes(raw[4:8], "big", signed=True)))
    return vals[-1] if vals else None


def main():
    c0 = counts()
    if c0 is None:
        print(json.dumps({"ok": False, "error": "no 0x311 frames"}))
        return 1
    lease = req("POST", "/api/lease/acquire",
                {"controller": CTRL, "takeover": False}).get("lease")
    if not lease:
        print(json.dumps({"ok": False, "error": "lease refused"}))
        return 1
    sent = 0
    t0 = time.time()
    try:
        while time.time() - t0 < DURATION:
            req("POST", "/api/drive", {"lin": SPEED, "ang": 0.0}, lease=lease)
            sent += 1
            time.sleep(0.1)
    finally:
        try:
            req("POST", "/api/drive", {"lin": 0.0, "ang": 0.0}, lease=lease)
        except Exception:
            pass
        req("POST", "/api/lease/release", {"controller": CTRL}, lease=lease)
    time.sleep(0.4)
    c1 = counts()
    if c1 is None:
        print(json.dumps({"ok": False, "error": "no 0x311 frames after"}))
        return 1

    d_left = c1[0] - c0[0]
    d_right = c1[1] - c0[1]
    d_mean = (d_left + d_right) / 2.0
    nominal_m = SPEED * DURATION
    counts_per_m = abs(d_mean) / nominal_m if nominal_m else None
    calib = {
        "source": "timed straight pulse vs CAN 0x311",
        "speed_mps": SPEED,
        "duration_s": DURATION,
        "nominal_m": nominal_m,
        "counts_before": list(c0),
        "counts_after": list(c1),
        "delta_left": d_left,
        "delta_right": d_right,
        "delta_mean": d_mean,
        "counts_per_m": round(counts_per_m, 2) if counts_per_m else None,
        "note": ("nominal distance assumes the base holds the commanded speed; "
                 "treat counts_per_m as +/-5% until cross-checked against a tape measure"),
        "commands_sent": sent,
    }
    path = os.path.join(HERE, "chassis_calib.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(calib, f, ensure_ascii=False, indent=2)
    calib["saved"] = path
    print(json.dumps(calib, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
