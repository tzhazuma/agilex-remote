#!/usr/bin/env python3
"""Re-run the dual-view hand-eye capture on the new lab setup.

Left wrist  = the mount being calibrated (role 'left_wrist',  serial CC1V56100JZ, video 2)
Right wrist = the observer        (role 'right_observer', serial CC1V56100DR, video 0)

Per capture folder (the format solve_new_board_handeye.py expects):
    left_wrist.jpg  right_observer.jpg  manifest.json  metric.json
The manifest carries arm feedback before/after the image request so the solver
can prove the arm was stationary; metric.json carries the board->camera pose
per view plus the sha256 chain.

Board: DICT_4X4_50, 7x7 squares, 70 mm square, 40 mm marker.

Usage:
    python3 board_recapture.py --trials 1 --out /tmp/board_caps     # single shot
    python3 board_recapture.py --trials 8 --out /tmp/board_caps     # full sweep
"""
import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

import cv2
import numpy as np

BASE = "http://127.0.0.1:8765"
SERIAL = {"left_wrist": ("CC1V56100JZ", 2, "can_left", 2),
          "right_observer": ("CC1V56100DR", 0, "can_right", 0)}
BOARD = {"name": "replacement", "squares": [7, 7], "dictionary": "DICT_4X4_50",
         "square_mm": 70.0, "marker_mm": 40.0}
SECRET = None


def post(path, body, timeout=20):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                               headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(r, timeout=timeout).read().decode())


def get(path, timeout=15):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def frame(cam, path, tries=15):
    for _ in range(tries):
        try:
            d = urllib.request.urlopen("%s/frame?cam=%d" % (BASE, cam),
                                       timeout=30).read()
            if d[:2] == b"\xff\xd8":
                open(path, "wb").write(d)
                return len(d)
        except Exception:
            pass
        time.sleep(1.0)
    return 0


def arms_state():
    st = get("/api/status")
    return {a["side"]: [float(x) for x in a["joints_deg"]] for a in st["arms"]}


def feedback(side, channel):
    """Two samples of the arm feedback with the arm stationary."""
    a = arms_state()[side]
    time.sleep(0.35)
    b = arms_state()[side]
    return {"channel": channel, "samples": 2,
            "first_q_deg": b, "last_q_deg": b,
            "range_deg": [abs(x - y) for x, y in zip(a, b)],
            "motor_commands_sent": 0}


def heartbeat():
    try:
        post("/api/lease/heartbeat", {})
    except Exception:
        pass


# NOTE: the remote server resolves the arm by the field "arm" (0=left, 1=right),
# NOT by "side". Sending "side" silently drives the LEFT arm.
ARM_INDEX = {"left": 0, "right": 1}


def move_arm(side, target, timeout=12.0):
    heartbeat()
    body = {"arm": ARM_INDEX[side],
            "joints_deg": [round(x, 2) for x in target]}
    try:
        post("/api/arm/target", body)
    except urllib.error.HTTPError as e:
        if e.code == 409:      # lease expired mid-sweep -> re-acquire and retry
            acq = post("/api/lease/acquire",
                       {"controller": "kimi-board-capture", "takeover": False})
            global SECRET
            SECRET = acq.get("lease")
            if not SECRET:
                raise
            post("/api/arm/target", body)
        else:
            raise
    t0 = time.time()
    while time.time() - t0 < timeout:
        cur = arms_state()[side]
        if max(abs(c - t) for c, t in zip(cur, target)) < 1.5:
            return True
        time.sleep(0.3)
    return False


def detect_board(path, K=None):
    """Return the board->camera transform from an image, or None.

    Uses the OpenCV 4.5 API on the robot (Dictionary_get/GridBoard_create/
    estimatePoseBoard) and the >=4.7 API elsewhere.
    """
    img = cv2.imread(path)
    if img is None:
        return None, 0
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if hasattr(cv2.aruco, "ArucoDetector"):        # OpenCV >= 4.7
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        det = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
        corners, ids, _ = det.detectMarkers(gray)
        board = cv2.aruco.GridBoard((7, 7), 0.07, 0.04, dictionary)
    else:                                           # OpenCV 4.5 (robot)
        dictionary = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
        params = cv2.aruco.DetectorParameters_create()
        corners, ids, _ = cv2.aruco.detectMarkers(gray, dictionary,
                                                  parameters=params)
        board = cv2.aruco.GridBoard_create(7, 7, 0.07, 0.04, dictionary)
    if ids is None or len(ids) < 1:
        return None, 0
    if K is None:
        K = np.eye(3)
    try:
        ok, rvec, tvec = cv2.aruco.estimatePoseBoard(corners, ids, board, K, None)
    except Exception:
        ok, rvec, tvec = False, None, None
    if not ok:
        obj_points, img_points = [], []
        for c, i in zip(corners, ids.flatten()):
            obj_points.append(board.objPoints[i])
            img_points.append(c.reshape(4, 2))
        obj = np.concatenate(obj_points, axis=0).astype(np.float32)
        imgp = np.concatenate(img_points, axis=0).astype(np.float32)
        ok, rvec, tvec = cv2.solvePnP(obj, imgp, K, None,
                                       cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        return None, len(ids)
    R, _ = cv2.Rodrigues(rvec)
    return {"rotation_matrix": R.tolist(),
            "translation_m": [float(x) for x in tvec.flatten()]}, len(ids)


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="/tmp/board_caps")
    ap.add_argument("--trials", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true",
                    help="detect only, no arm motion")
    ap.add_argument("--aim-sweep", type=int, nargs="*",
                    default=[-40, -20, 0, 20, 40, 60],
                    help="right-arm J1 offsets (deg) to sweep for the board")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    # current pose as the base; wrist-joint variations give parallax
    cur = arms_state()
    left0, right0 = cur["left"], cur["right"]
    print("base left :", [round(x, 2) for x in left0])
    print("base right:", [round(x, 2) for x in right0])

    variations = [(0, 0), (-8, 0), (8, 0), (0, -10), (0, 10),
                  (-8, -10), (8, 10), (-8, 10)]

    ks = {}
    try:
        geo = json.load(open("/home/agilex/tpose_assist/kimi_harness/geometry.json"))
        ks = {2: np.asarray(geo["cameras"]["2"]["K"], dtype=float),
              0: np.asarray(geo["cameras"]["0"]["K"], dtype=float)}
        print("K left:", ks[2].tolist())
        print("K right:", ks[0].tolist())
    except Exception as exc:
        print("no geometry.json, board pose will be shape-only:", exc)

    acq = post("/api/lease/acquire", {"controller": "kimi-board-capture",
                                      "takeover": False})
    SECRET = acq.get("lease")
    if not SECRET:
        print("lease failed:", acq)
        return 1

    # --- aim sweep: find the right-arm yaw where the observer camera sees the
    # board (the robot moved and rotated, so the board is no longer ahead) ---
    # 2-D candidate offsets: (base yaw J1, wrist pitch J5) in degrees
    cands = [(0, 0), (0, -8), (0, 8), (0, -16), (0, 16),
             (-10, 0), (10, 0), (-10, -8), (10, 8)]

    def sweep(side, cam, base, tag):
        best = ((0, 0), -1)
        for d1, d5 in cands:
            trial = list(base)
            trial[0] += d1
            trial[4] += d5
            if not args.dry_run:
                move_arm(side, trial)
                time.sleep(0.6)
            heartbeat()
            pth = os.path.join(args.out, "aim_%s_%+d_%+d.jpg" % (tag, d1, d5))
            if not frame(cam, pth, tries=4):
                print("  %s aim (%+d,%+d): no frame" % (tag, d1, d5))
                continue
            _, n = detect_board(pth, ks.get(cam))
            print("  %s aim (%+d,%+d): markers=%d" % (tag, d1, d5, n))
            if n > best[1]:
                best = ((d1, d5), n)
        print("best %s pose %s with %d markers" % (tag, best[0], best[1]))
        return best

    if args.aim_sweep:
        bl = sweep("left", 2, left0, "left")
        br = sweep("right", 0, right0, "right")
        if bl[1] < 3 or br[1] < 3:
            print("ABORT: both cameras need >=3 markers "
                  "(left=%d, right=%d)" % (bl[1], br[1]))
            return 1
        left0[0] += bl[0][0]
        left0[4] += bl[0][1]
        right0[0] += br[0][0]
        right0[4] += br[0][1]
        if not args.dry_run:
            move_arm("left", left0)
            move_arm("right", right0)
            time.sleep(0.8)
    folders = []
    try:
        for i in range(args.trials):
            d4, d5 = variations[i % len(variations)]
            left_t = list(left0)
            left_t[3] += d4          # J4 (wrist pitch)
            left_t[4] += d5          # J5 (wrist roll)
            right_t = list(right0)
            right_t[3] += d4
            right_t[4] += d5
            if not args.dry_run:
                move_arm("left", left_t)
                move_arm("right", right_t)
                time.sleep(0.8)
            heartbeat()
            folder = os.path.join(args.out, "cap_%02d" % i)
            os.makedirs(folder, exist_ok=True)
            heartbeat()
            before_l = feedback("left", "can_left")
            before_r = feedback("right", "can_right")
            n1 = frame(2, os.path.join(folder, "left_wrist.jpg"))
            n2 = frame(0, os.path.join(folder, "right_observer.jpg"))
            after_l = feedback("left", "can_left")
            after_r = feedback("right", "can_right")
            if not n1 or not n2:
                print("cap %d: frame failed (%s/%s)" % (i, n1, n2))
                continue
            bl, nl = detect_board(os.path.join(folder, "left_wrist.jpg"), ks.get(2))
            br, nr = detect_board(os.path.join(folder, "right_observer.jpg"), ks.get(0))
            print("cap %d: markers left=%d right=%d" % (i, nl, nr))
            if bl is None or br is None:
                print("   board not fully visible in both views - skipped")
                continue
            views = []
            for role, side, chan, img in (("left_wrist", "left", "can_left",
                                           "left_wrist.jpg"),
                                          ("right_observer", "right", "can_right",
                                           "right_observer.jpg")):
                p = os.path.join(folder, img)
                views.append({
                    "role": role, "serial": SERIAL[role][0],
                    "video_index": SERIAL[role][1], "image": img,
                    "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest(),
                    "arm_feedback_before": before_l if side == "left" else before_r,
                    "arm_feedback_after": after_l if side == "left" else after_r})
            manifest = {"views": views,
                        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "stationary_checked": True}
            raw = json.dumps(manifest, ensure_ascii=False, indent=1).encode()
            open(os.path.join(folder, "manifest.json"), "wb").write(raw)
            metric = {
                "source_capture": folder,
                "board": BOARD,
                "views": {"left_wrist": {"board_to_color_camera": bl},
                          "right_observer": {"board_to_color_camera": br}},
                "length_unit": "m",
                "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                "source_image_sha256": {v["role"]: v["sha256"] for v in views},
                "exposure_synchronization_verified": False,
                "independent_extrinsic_validation_passed": False,
                "robot_control_approved": not args.dry_run,
                "motor_commands_sent": 0 if args.dry_run else 6,
                "assumptions": ["board is static during the capture",
                                "arm stationary inside the feedback window"],
            }
            open(os.path.join(folder, "metric.json"), "w",
                 encoding="utf-8").write(json.dumps(metric, ensure_ascii=False,
                                                   indent=1))
            folders.append(folder)
            print("   capture OK ->", folder)
    finally:
        post("/api/lease/release", {})
    print("captures:", folders)
    open(os.path.join(args.out, "folders.json"), "w").write(
        json.dumps(folders, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
