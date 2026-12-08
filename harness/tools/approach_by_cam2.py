#!/usr/bin/env python3
"""Approach the board using the left wrist camera as the distance sensor.

Why cam2: after the robot was moved, the right wrist no longer sees the board,
but the left wrist does (7 markers, ~1.1 m). Each step drives a closed-loop
8 cm (CAN 0x311), then re-measures.

Aborts when:
  * the board leaves the view
  * the measured distance stops decreasing (contact / obstruction proxy)
  * the configured minimum distance is reached
Always ends with a zero-velocity command.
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


def board_m(cam):
    r = run("board_in_camera", {"cam": cam})
    if not r.get("ok") or not r.get("valid"):
        return None, r.get("note") or r.get("error"), None
    return r["distance_m"]["mean"], None, r["markers"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cam", type=int, default=2)
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--step-m", type=float, default=0.08)
    ap.add_argument("--stop-m", type=float, default=0.60)
    ap.add_argument("--min-progress-m", type=float, default=0.01)
    args = ap.parse_args()

    log = {"cam": args.cam, "steps": [], "stop_reason": None}
    d, err, marks = board_m(args.cam)
    log["start_m"] = d
    log["start_markers"] = marks
    if d is None:
        print(json.dumps({"ok": False, "error": "board not visible: %s" % err},
                         ensure_ascii=False))
        return 1
    if d <= args.stop_m:
        print(json.dumps({"ok": True, "note": "already within %.2f m" % args.stop_m,
                          "distance_m": d}, ensure_ascii=False))
        return 0

    prev = d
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
        d, err, marks = board_m(args.cam)
        entry.update({"distance_m": d, "markers": marks})
        log["steps"].append(entry)
        if d is None:
            log["stop_reason"] = "board lost from view"
            break
        gain = prev - d
        entry["gain_m"] = round(gain, 4)
        if gain < args.min_progress_m:
            log["stop_reason"] = ("distance not decreasing (%.1f mm) - possible obstruction"
                                  % (gain * 1000))
            break
        prev = d
        if d <= args.stop_m:
            log["stop_reason"] = "reached %.2f m" % args.stop_m
            break
    else:
        log["stop_reason"] = "completed %d steps" % args.steps

    run("drive_stop", {})
    log["ok"] = True
    log["final_m"] = prev
    print(json.dumps(log, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
