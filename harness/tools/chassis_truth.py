#!/usr/bin/env python3
"""One-off chassis truth probe: does a drive pulse move the wheels, and which
feedback channel notices?

Sequence: read status + 0x311 -> lease -> drive 0.6 s -> zero -> read again.
Read-only apart from that single short pulse.
"""
import json
import re
import subprocess
import time
import urllib.request

API = "http://127.0.0.1:8765"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
CTRL = "kimi-chassis-truth"


def req(method, path, body=None, lease=None, timeout=8):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method)
    if data:
        r.add_header("Content-Type", "application/json")
    if lease:
        r.add_header("X-Control-Lease", lease)
    with OP.open(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def chassis():
    st = req("GET", "/api/status")
    ch = st.get("chassis") or {}
    return {k: ch.get(k) for k in ("odom_x", "odom_y", "lin_x", "ang_z", "error_code")}


def counters(duration=1.2):
    try:
        # -T is an *inactivity* timer: on a busy bus it never fires, so bound by
        # frame count instead and let subprocess.run enforce the wall clock.
        out = subprocess.run(["candump", "-n", "100", "any,311:7ff"],
                             capture_output=True, text=True,
                             timeout=duration + 5).stdout
    except Exception as exc:
        return {"error": repr(exc)}
    vals = []
    for line in out.splitlines():
        m = re.search(r"311\s+\[8\]\s+((?:[0-9A-Fa-f]{2}\s*){8})", line)
        if m:
            raw = bytes(int(h, 16) for h in m.group(1).split())
            vals.append((int.from_bytes(raw[0:4], "big", signed=True),
                         int.from_bytes(raw[4:8], "big", signed=True)))
    if len(vals) < 2:
        return {"frames": len(vals)}
    return {"frames": len(vals), "first": list(vals[0]), "last": list(vals[-1]),
            "delta": [vals[-1][0] - vals[0][0], vals[-1][1] - vals[0][1]]}


def main():
    rep = {"before_status": chassis(), "before_can": counters()}
    lease = req("POST", "/api/lease/acquire",
                {"controller": CTRL, "takeover": False}).get("lease")
    if not lease:
        print(json.dumps({"ok": False, "error": "lease refused"}, ensure_ascii=False))
        return 1
    try:
        rep["during"] = []
        t0 = time.time()
        while time.time() - t0 < 0.6:
            req("POST", "/api/drive", {"lin": 0.06, "ang": 0.0}, lease=lease)
            rep["during"].append(chassis())
            time.sleep(0.1)
    finally:
        try:
            req("POST", "/api/drive", {"lin": 0.0, "ang": 0.0}, lease=lease)
        except Exception:
            pass
        req("POST", "/api/lease/release", {"controller": CTRL}, lease=lease)
    time.sleep(0.3)
    rep["after_status"] = chassis()
    rep["after_can"] = counters()
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
