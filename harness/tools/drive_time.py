#!/usr/bin/env python3
"""Time-based /api/drive at a fixed rate.

Why this exists: `drive_distance` closes the loop on CAN 0x311 counters, and on
this robot those counters keep incrementing while the chassis does not move, so
it reports travel that never happened.  The only actuator path that produced
real displacement was a tight `/api/drive` loop, which also keeps the 300 ms
watchdog fed.  So: send the velocity at a fixed rate for a fixed time, then
always zero and release.

Leased requests need the `X-Control-Lease` header with the secret returned by
`/api/lease/acquire`.
"""
import argparse
import json
import threading
import time
import urllib.error
import urllib.request

S = "http://127.0.0.1:8765"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SECRET = {"v": ""}


def req(path, body=None, method=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    m = method or ("POST" if data is not None else "GET")
    r = urllib.request.Request(S + path, data=data, method=m)
    if data:
        r.add_header("Content-Type", "application/json")
    if SECRET["v"] and path != "/api/lease/acquire":
        r.add_header("X-Control-Lease", SECRET["v"])
    with OP.open(r, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def heartbeat(stop, every=5.0):
    while not stop.is_set():
        stop.wait(every)
        if stop.is_set():
            return
        try:
            req("/api/lease/heartbeat", {}, timeout=5)
        except Exception:
            return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lin", type=float, required=True)
    ap.add_argument("--ang", type=float, default=0.0)
    ap.add_argument("--seconds", type=float, required=True)
    ap.add_argument("--hz", type=float, default=20.0)
    a = ap.parse_args()

    ctl = "kimi-drive-%d" % int(time.time())
    lz = req("/api/lease/acquire",
             {"controller": ctl, "takeover": True, "confirm": "TAKEOVER"}, timeout=10)
    if not lz.get("ok"):
        print(json.dumps({"ok": False, "stage": "lease", "resp": lz}, ensure_ascii=False))
        return 1
    SECRET["v"] = lz.get("lease") or lz.get("secret") or ""

    stop = threading.Event()
    threading.Thread(target=heartbeat, args=(stop,), daemon=True).start()

    out = {"ok": True, "lin": a.lin, "ang": a.ang, "seconds": a.seconds, "sends": 0}
    per = 1.0 / a.hz
    t0 = time.time()
    try:
        while True:
            el = time.time() - t0
            if el >= a.seconds:
                break
            req("/api/drive", {"lin": a.lin, "ang": a.ang}, timeout=5)
            out["sends"] += 1
            slack = per - (time.time() - t0 - el)
            if slack > 0:
                time.sleep(slack)
        out["elapsed_s"] = round(time.time() - t0, 3)
        out["commanded_m"] = round(a.lin * out["elapsed_s"], 4)
        out["commanded_rad"] = round(a.ang * out["elapsed_s"], 4)
    finally:
        try:
            req("/api/drive", {"lin": 0.0, "ang": 0.0}, timeout=5)
        except Exception as exc:
            out["zero_error"] = repr(exc)
        stop.set()
        try:
            req("/api/lease/release", {"controller": ctl}, timeout=5)
        except Exception as exc:
            out["release_error"] = repr(exc)

    st = req("/api/status", timeout=10)
    out["chassis"] = st.get("chassis")
    out["lease"] = st.get("lease")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
