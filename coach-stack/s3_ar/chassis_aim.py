#!/usr/bin/env python3
"""Bring the board back into the LEFT wrist view by rotating the chassis a
little (the base rotated during earlier tests, so the board left the left
arm's reachable yaw sector). Reports marker counts before/after.

Nothing else moves: the left arm is first parked at its known base pose.
"""
import json
import math
import os
import sys
import time

sys.path.insert(0, "/tmp")
import numpy as np
import board_recapture as BR

LEFT_BASE = [-20.0, 0.24, 0.0, 2.99, 32.53, -9.31]
RIGHT_BASE = [9.81, 0.24, 0.0, 2.95, 20.93, -9.36]   # J5 -6 (8 markers)


def markers(cam, K, tag):
    p = "/tmp/rot_%s.jpg" % tag
    if not BR.frame(cam, p, tries=6):
        return -1
    _, n = BR.detect_board(p, K)
    return n


def main():
    geo = json.load(open("/home/agilex/tpose_assist/kimi_harness/geometry.json"))
    K2 = np.asarray(geo["cameras"]["2"]["K"], dtype=float)
    K0 = np.asarray(geo["cameras"]["0"]["K"], dtype=float)
    acq = {}
    for _ in range(30):
        acq = BR.post("/api/lease/acquire", {"controller": "kimi-chassis-aim",
                                             "takeover": False})
        if acq.get("lease"):
            break
        time.sleep(2.0)
    BR.SECRET = acq.get("lease")
    if not BR.SECRET:
        print("lease failed:", acq)
        return 1
    try:
        BR.move_arm("left", LEFT_BASE)
        BR.move_arm("right", RIGHT_BASE)
        time.sleep(1.5)
        print("left markers before :", markers(2, K2, "L0"))
        print("right markers before:", markers(0, K0, "R0"))
        for ang, secs in ((0.25, 2.8), (-0.25, 2.8), (0.25, 2.8)):
            for i in range(int(secs / 0.1)):
                BR.post("/api/drive", {"lin": 0.0, "ang": ang})
                if i % 15 == 14:
                    BR.post("/api/lease/heartbeat", {})
                time.sleep(0.1)
            BR.post("/api/drive", {"lin": 0.0, "ang": 0.0})
            time.sleep(1.0)
            lm = markers(2, K2, "L%s" % ang)
            rm = markers(0, K0, "R%s" % ang)
            print("after ang %.2f x%.1fs: left=%d right=%d" % (ang, secs, lm, rm))
            if lm >= 5 and rm >= 5:
                print("good pose reached")
                return 0
        return 1
    finally:
        BR.post("/api/drive", {"lin": 0.0, "ang": 0.0})
        BR.post("/api/lease/release", {})


if __name__ == "__main__":
    sys.exit(main())
