#!/usr/bin/env python3
"""Report whether another controller is quiet enough to take the lease.

Read-only. Answers: "can I run a 20 s motion test without stepping on someone
else's episode?" Evidence is the API lease plus the server's own AUDIT log.

Usage (on the robot):
    python3 tools/wait_window.py [--window 120] [--lookback 300]
Exit code 0 = window open, 1 = busy, 2 = cannot tell.
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request

API = "http://127.0.0.1:8765"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MOTION_PATHS = ("/api/arm", "/api/arm/target", "/api/gripper", "/api/drive",
                "/api/traj", "/api/movec")


def status():
    with OPENER.open(API + "/api/status", timeout=6) as r:
        return json.loads(r.read().decode())


def audit_events(lookback_s):
    try:
        out = subprocess.run(
            ["journalctl", "-u", "agilex-remote", "--since", "-%ds" % lookback_s, "--no-pager"],
            capture_output=True, text=True, timeout=20).stdout
    except Exception as exc:
        return None, repr(exc)
    events = []
    for line in out.splitlines():
        m = re.search(r"AUDIT (\{.*\})", line)
        if not m:
            continue
        try:
            rec = json.loads(m.group(1))
        except Exception:
            continue
        if rec.get("path") in MOTION_PATHS:
            events.append(rec)
    return events, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", type=int, default=120, help="required quiet seconds")
    ap.add_argument("--lookback", type=int, default=300, help="how far back to read")
    args = ap.parse_args()

    try:
        st = status()
    except Exception as exc:
        print(json.dumps({"ok": False, "error": "status unavailable: %r" % exc}))
        return 2

    lease = st.get("lease") or {}
    estop = bool(st.get("estop"))
    faults = {a["side"]: sum(len(x) for x in (a.get("faults") or []))
              for a in st.get("arms", [])}

    events, err = audit_events(args.lookback)
    if events is None:
        print(json.dumps({"ok": False, "error": "journalctl unavailable: %s" % err,
                          "lease": lease, "estop": estop}, ensure_ascii=False))
        return 2

    now = time.time()
    last = None
    last_ctrl = None
    for rec in events:
        ts = rec.get("ts")
        if not ts:
            continue
        try:
            t = time.mktime(time.strptime(ts.replace("Z", ""), "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            continue
        if last is None or t > last:
            last = t
            last_ctrl = rec.get("controller")
    quiet_s = None if last is None else int(now - last)
    foreign = sorted({r.get("controller") for r in events if r.get("controller")})

    open_window = (
        not lease.get("held")
        and not estop
        and all(v == 0 for v in faults.values())
        and (quiet_s is None or quiet_s >= args.window)
    )
    report = {
        "ok": True,
        "window_open": bool(open_window),
        "quiet_seconds": quiet_s,
        "required_quiet": args.window,
        "lease_held": lease.get("held"),
        "lease_controller": lease.get("controller"),
        "estop": estop,
        "arm_faults": faults,
        "recent_controllers": foreign,
        "motion_events_in_lookback": len(events),
        "last_motion_controller": last_ctrl,
        "verdict": (
            "idle enough to take the lease" if open_window else
            "busy: %s" % (
                "lease held by %r" % lease.get("controller") if lease.get("held") else
                "last motion %ss ago by %r" % (quiet_s, last_ctrl) if quiet_s is not None else
                "estop or arm fault"
            )
        ),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if open_window else 1


if __name__ == "__main__":
    sys.exit(main())
