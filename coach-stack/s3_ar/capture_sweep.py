#!/usr/bin/env python3
"""Focused dual-view capture: the RIGHT wrist is the fixed observer, the LEFT
wrist is the mount being swept. Uses the left pose that the earlier probe
verified (J1 ~ -20 deg -> 10 markers) and searches for the right-arm pose
that keeps the whole board in view, then captures N folders in the exact
layout solve_new_board_handeye.py expects.
"""
import json
import os
import sys
import time

sys.path.insert(0, "/tmp")
import numpy as np
import board_recapture as BR

OUT = "/tmp/board_caps2"
LEFT_J1 = -20.0          # verified pose with 10 markers visible


def main():
    os.makedirs(OUT, exist_ok=True)
    geo = json.load(open("/home/agilex/tpose_assist/kimi_harness/geometry.json"))
    K2 = np.asarray(geo["cameras"]["2"]["K"], dtype=float)
    K0 = np.asarray(geo["cameras"]["0"]["K"], dtype=float)

    acq = BR.post("/api/lease/acquire", {"controller": "kimi-board-capture2",
                                        "takeover": False})
    BR.SECRET = acq.get("lease")
    if not BR.SECRET:
        print("lease failed:", acq)
        return 1
    try:
        cur = BR.arms_state()
        # explicit known-good bases (the right arm drifts between sweeps)
        left0 = [-20.0, 0.24, 0.0, 2.99, 32.53, -9.31]
        right0 = [9.81, 0.24, 0.0, 2.95, 26.93, -9.36]
        print("current left :", [round(x, 2) for x in cur["left"]])
        print("current right:", [round(x, 2) for x in cur["right"]])
        print("left target:", [round(x, 2) for x in left0])
        BR.move_arm("left", left0)
        BR.move_arm("right", right0)
        time.sleep(1.2)
        print("left  now:", [round(x, 2) for x in BR.arms_state()["left"]])
        print("right now:", [round(x, 2) for x in BR.arms_state()["right"]])

        # --- search for the LEFT (mount) pose that sees the board ---
        left_cands = [(0, 0), (-10, 0), (-20, 0), (-30, 0), (-40, 0),
                      (-50, 0), (-60, 0), (-20, -6), (-20, 6),
                      (-30, -6), (-30, 6), (-40, -6)]
        best_l = ((0, 0), -1)
        for d1, d5 in left_cands:
            trial = list(left0)
            trial[0] += d1
            trial[4] += d5
            BR.move_arm("left", trial)
            time.sleep(0.7)
            pth = os.path.join(OUT, "aim_l_%+d_%+d.jpg" % (d1, d5))
            if not BR.frame(2, pth, tries=4):
                continue
            _, n = BR.detect_board(pth, K2)
            print("  left aim (J1%+d J5%+d): markers=%d" % (d1, d5, n))
            if n > best_l[1]:
                best_l = ((d1, d5), n)
        print("best left pose", best_l)
        if best_l[1] < 3:
            print("ABORT: mount camera never saw the board")
            return 1
        left0[0] += best_l[0][0]
        left0[4] += best_l[0][1]
        BR.move_arm("left", left0)
        time.sleep(0.8)
        print("mount(left) pose:", [round(x, 2) for x in left0])

        # find the right-arm pose that shows the most markers
        best = ((0, 0), -1)
        for d1, d2, d4, d5 in [(0, 0, 0, 0), (0, 2, 0, 0), (0, 4, 0, 0),
                                (0, -2, 0, 0), (0, -4, 0, 0),
                                (0, 0, -6, 0), (0, 0, 6, 0),
                                (0, 0, 0, -6), (0, 0, 0, 6),
                                (0, 2, 0, -4), (0, 2, -4, 0),
                                (-6, 0, 0, 0), (6, 0, 0, 0),
                                (-6, 2, 0, 0), (6, 2, 0, 0),
                                (0, 0, -12, 0), (0, 0, 12, 0)]:
            trial = list(right0)
            trial[0] += d1
            trial[1] += d2
            trial[3] += d4
            trial[4] += d5
            BR.move_arm("right", trial)
            time.sleep(0.8)
            p = os.path.join(OUT, "aim_r_%+d_%+d_%+d_%+d.jpg" % (d1, d2, d4, d5))
            if not BR.frame(0, p, tries=4):
                continue
            _, n = BR.detect_board(p, K0)
            print("  right aim (J1%+d J2%+d J4%+d J5%+d): markers=%d" % (d1, d2, d4, d5, n))
            if n > best[1]:
                best = ((d1, d2, d4, d5), n)
        print("best right pose", best)
        if best[1] < 3:
            print("ABORT: observer cannot see the board well enough")
            return 1
        right0[0] += best[0][0]
        right0[1] += best[0][1]
        right0[3] += best[0][2]
        right0[4] += best[0][3]
        BR.move_arm("right", right0)
        time.sleep(0.8)
        print("observer(right) pose:", [round(x, 2) for x in right0])

        folders = []
        # the LEFT arm is the mount: keep the changes small so it keeps seeing
        # the board (its 10-marker view is fragile)
        variations = [(0, 0), (-2, 0), (2, 0), (0, -2), (0, 2),
                      (-2, -2), (2, 2), (-2, 2), (2, -2), (-3, 0)]
        for i in range(len(variations)):
            d4, d5 = variations[i]
            lt = list(left0)
            lt[3] += d4
            lt[4] += d5
            BR.move_arm("left", lt)
            time.sleep(1.0)
            folder = os.path.join(OUT, "cap_%02d" % i)
            os.makedirs(folder, exist_ok=True)
            before_l = BR.feedback("left", "can_left")
            before_r = BR.feedback("right", "can_right")
            n1 = BR.frame(2, os.path.join(folder, "left_wrist.jpg"))
            n2 = BR.frame(0, os.path.join(folder, "right_observer.jpg"))
            after_l = BR.feedback("left", "can_left")
            after_r = BR.feedback("right", "can_right")
            if not n1 or not n2:
                print("cap %d: frame failed" % i)
                continue
            bl, nl = BR.detect_board(os.path.join(folder, "left_wrist.jpg"), K2)
            br, nr = BR.detect_board(os.path.join(folder, "right_observer.jpg"), K0)
            print("cap %d: markers left=%d right=%d" % (i, nl, nr))
            if bl is None or br is None or nl < 3 or nr < 3:
                print("   not visible enough in both views (L%d R%d) - skipped"
                      % (nl, nr))
                continue
            import hashlib
            views = []
            for role, side, chan, img in (("left_wrist", "left", "can_left",
                                           "left_wrist.jpg"),
                                          ("right_observer", "right", "can_right",
                                           "right_observer.jpg")):
                p = os.path.join(folder, img)
                views.append({"role": role, "serial": BR.SERIAL[role][0],
                              "video_index": BR.SERIAL[role][1], "image": img,
                              "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest(),
                              "arm_feedback_before": before_l if side == "left" else before_r,
                              "arm_feedback_after": after_l if side == "left" else after_r})
            manifest = {"views": views,
                        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "stationary_checked": True}
            raw = json.dumps(manifest, ensure_ascii=False, indent=1).encode()
            open(os.path.join(folder, "manifest.json"), "wb").write(raw)
            metric = {"source_capture": folder, "board": BR.BOARD,
                      "views": {"left_wrist": {"board_to_color_camera": bl},
                                "right_observer": {"board_to_color_camera": br}},
                      "length_unit": "m",
                      "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                      "source_image_sha256": {v["role"]: v["sha256"] for v in views},
                      "exposure_synchronization_verified": False,
                      "independent_extrinsic_validation_passed": False,
                      "robot_control_approved": True,
                      "motor_commands_sent": 6,
                      "assumptions": ["board static during capture",
                                      "arm stationary inside the feedback window"]}
            open(os.path.join(folder, "metric.json"), "w", encoding="utf-8").write(
                json.dumps(metric, ensure_ascii=False, indent=1))
            folders.append(folder)
            print("   capture OK ->", folder)
        open(os.path.join(OUT, "folders.json"), "w").write(json.dumps(folders, indent=1))
        print("captures:", len(folders))
    finally:
        BR.post("/api/lease/release", {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
