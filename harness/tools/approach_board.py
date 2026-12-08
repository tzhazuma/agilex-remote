#!/usr/bin/env python3
"""Approach the board in bounded steps, measuring after each one.

Stops early when the wrist camera reports the board closer than --stop-m,
which is also the collision guard: the board sits on the table, so "board too
close" is a proxy for "about to touch the table".
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

B = "http://127.0.0.1:8790"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=200):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(B + path, data=data, method="POST" if data else "GET")
    if data:
        r.add_header("Content-Type", "application/json")
    try:
        with OP.open(r, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        finally:
            exc.close()


def run(skill, args):
    p = call("/propose", {"skill": skill, "args": args})
    if not p.get("ok"):
        return {"ok": False, "stage": "propose", "error": p.get("error")}
    c = call("/commit", {"proposal_id": p["proposal_id"]})
    return (c.get("receipt") or {}).get("result") or {"ok": False, "stage": "commit"}


def board_distance():
    r = run("board_in_camera", {"cam": 0})
    if not r.get("ok") or not r.get("valid"):
        return None, r.get("note") or r.get("error")
    d = r["distance_m"]
    return d["mean"], None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=3)
    ap.add_argument("--step-m", type=float, default=0.04)
    ap.add_argument("--stop-m", type=float, default=0.45)
    args = ap.parse_args()

    log = {"start_distance_m": None, "steps": [], "stop_reason": None}
    d, err = board_distance()
    log["start_distance_m"] = d
    if d is None:
        print(json.dumps({"ok": False, "error": "board not visible before moving: %s" % err},
                         ensure_ascii=False))
        return 1

    for i in range(args.steps):
        r = run("drive_distance", {"distance_m": args.step_m, "speed_mps": 0.05})
        entry = {"i": i + 1, "drive_ok": bool(r.get("ok")),
                 "measured_m": r.get("measured_m"), "error_mm": r.get("error_mm")}
        if not r.get("ok"):
            entry["error"] = r.get("error")
            log["steps"].append(entry)
            log["stop_reason"] = "drive failed"
            break
        time.sleep(0.4)
        d, err = board_distance()
        entry["distance_m"] = d
        log["steps"].append(entry)
        if d is None:
            log["stop_reason"] = "board lost from view"
            break
        if d < args.stop_m:
            log["stop_reason"] = "board closer than %.2f m" % args.stop_m
            break
    if log["stop_reason"] is None:
        log["stop_reason"] = "completed %d steps" % args.steps
    log["ok"] = True
    print(json.dumps(log, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
