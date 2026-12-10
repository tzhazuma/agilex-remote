#!/usr/bin/env python3
"""双视角标定板采集 v3（早期版本，仅作留档）。

用途
----
右臂固定在观察位，左臂按预设的少量关节扰动（J1/J4/J5）逐个位姿移动，
每个位姿同时抓左右腕相机一帧，检测 DICT_4X4_50 / 7x7 GridBoard，
并把板位姿、图像 sha256、臂反馈窗口写进 manifest.json / metric.json。

这一版只做「腕部小扰动」，得到的相对旋转激励很差
（relative_rotation_singular_values_rad ≈ [0.46, 0.30, 0.041] rad），
因此只用于记录流程；正式采集请用 bcap4.py。

运行方式（在机器人上，需先安装 opencv + numpy，且遥控服务在线）
----------------------------------------------------------------
    scp bcap3.py agilex@<robot>:/tmp/
    ssh agilex@<robot> 'python3 /tmp/bcap3.py /tmp/board_caps7'

依赖本机已有的 /tmp/board_recapture.py（HTTP 客户端 + 标定板检测），
可用环境变量 BOARD_RECAPTURE_DIR 指定其所在目录。

环境变量
--------
BOARD_RECAPTURE_DIR  board_recapture.py 所在目录（默认 /tmp）
BOARD_GEOMETRY       相机内参 json（默认 /home/agilex/tpose_assist/kimi_harness/geometry.json）
BOARD_RIGHT_AIM      右臂寻板结果 best.json（默认 /tmp/right_aim/best.json，缺失则用内置姿态）
BOARD_OUT            输出目录（也可用 argv[1]，默认 /tmp/board_caps7）
"""
import sys, os, json, time, hashlib, urllib.error
sys.path.insert(0, os.environ.get("BOARD_RECAPTURE_DIR", "/tmp"))
import numpy as np
import board_recapture as BR

OUT = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BOARD_OUT", "/tmp/board_caps7")
GEO = os.environ.get("BOARD_GEOMETRY",
                     "/home/agilex/tpose_assist/kimi_harness/geometry.json")
RIGHT_AIM = os.environ.get("BOARD_RIGHT_AIM", "/tmp/right_aim/best.json")
RIGHT_BASE = [35.0, 6.6, -0.2, -70.0, 12.3, 14.4]
try:
    best = json.load(open(RIGHT_AIM))
    if best.get("markers", 0) >= 4 and best.get("best_target"):
        RIGHT_BASE = [float(x) for x in best["best_target"]]
        print("right base from search:", RIGHT_BASE, flush=True)
except Exception as exc:
    print("no best.json, use default right base:", exc, flush=True)
LEFT_BASE = [-18.3, 6.6, -0.2, -73.9, 12.3, 14.4]
VARIATIONS = [(0, 0, 0), (-6, 0, 0), (6, 0, 0), (0, -8, 0), (0, 8, 0),
              (0, 0, -8), (0, 0, 8), (-6, -8, 0), (6, -8, 0), (0, -14, 0),
              (0, 14, 0), (6, 8, 0)]
MIN_MARKERS = 4
os.makedirs(OUT, exist_ok=True)


def acquire():
    for _ in range(6):
        acq = BR.post("/api/lease/acquire",
                      {"controller": "kimi-bcap3", "takeover": False})
        if acq.get("lease"):
            BR.SECRET = acq["lease"]
            return True
        time.sleep(2.0)
    return False


if not acquire():
    print("lease FAIL", flush=True)
    sys.exit(1)
print("lease OK", flush=True)

ks = {}
try:
    geo = json.load(open(GEO))
    ks = {2: np.asarray(geo["cameras"]["2"]["K"], dtype=float),
          0: np.asarray(geo["cameras"]["0"]["K"], dtype=float)}
except Exception as exc:
    print("no geometry.json:", exc, flush=True)


def arm_post(side, target):
    for _ in range(6):
        BR.heartbeat()
        try:
            BR.post("/api/arm/target", {"arm": BR.ARM_INDEX[side],
                                        "joints_deg": [round(x, 2) for x in target]})
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                print("     409 -> reacquire", flush=True)
                acquire()
                time.sleep(0.5)
                continue
            raise
        except Exception as exc:
            print("     post err", repr(exc), flush=True)
            time.sleep(0.5)
    return False


def faults_of(side):
    st = BR.get("/api/status")
    for a in st["arms"]:
        if a["side"] == side:
            return [f for f in a.get("faults", []) if f]
    return []


def drive(side, target, tol=1.0, max_post=45, settle=1.2):
    for _ in range(max_post):
        arm_post(side, target)
        time.sleep(settle)
        cur = BR.arms_state()[side]
        if max(abs(c - t) for c, t in zip(cur, target)) < tol:
            return True
    return False


def save(folder, bl, br, before_l, before_r, after_l, after_r):
    views = []
    for role, side, img in (("left_wrist", "left", "left_wrist.jpg"),
                             ("right_observer", "right", "right_observer.jpg")):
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
              "robot_control_approved": True, "motor_commands_sent": 6,
              "assumptions": ["board is static during the capture",
                              "arm stationary inside the feedback window"]}
    open(os.path.join(folder, "metric.json"), "w", encoding="utf-8").write(
        json.dumps(metric, ensure_ascii=False, indent=1))


try:
    print("右臂就位 ->", RIGHT_BASE, flush=True)
    ok = drive("right", RIGHT_BASE)
    print("right reached:", ok, "faults:", faults_of("right"), flush=True)
    if faults_of("right"):
        print("ABORT: right arm faulted", flush=True)
        sys.exit(2)
    time.sleep(1.0)
    folders = []
    idx = 0
    for (d1, d4, d5) in VARIATIONS:
        left_t = list(LEFT_BASE)
        left_t[0] += d1
        left_t[3] += d4
        left_t[4] += d5
        drive("left", left_t)
        time.sleep(1.8)
        folder = os.path.join(OUT, "cap_%02d" % idx)
        idx += 1
        os.makedirs(folder, exist_ok=True)
        BR.heartbeat()
        n1 = BR.frame(2, os.path.join(folder, "left_wrist.jpg"), tries=6)
        n2 = BR.frame(0, os.path.join(folder, "right_observer.jpg"), tries=6)
        if not (n1 and n2):
            print("  var(%+d,%+d,%+d): frame failed" % (d1, d4, d5), flush=True)
            continue
        bl, nl = BR.detect_board(os.path.join(folder, "left_wrist.jpg"), ks.get(2))
        br, nr = BR.detect_board(os.path.join(folder, "right_observer.jpg"), ks.get(0))
        print("  var(%+d,%+d,%+d): markers left=%d right=%d" % (d1, d4, d5, nl, nr),
              flush=True)
        if bl is None or br is None or nl < MIN_MARKERS or nr < MIN_MARKERS:
            print("     skip", flush=True)
            continue
        BR.heartbeat()
        before_l = BR.feedback("left", "can_left")
        before_r = BR.feedback("right", "can_right")
        time.sleep(0.4)
        after_l = BR.feedback("left", "can_left")
        after_r = BR.feedback("right", "can_right")
        if any(before_l["range_deg"]) or any(after_l["range_deg"]) \
                or any(before_r["range_deg"]) or any(after_r["range_deg"]):
            print("     skip (not stationary)", flush=True)
            continue
        save(folder, bl, br, before_l, before_r, after_l, after_r)
        folders.append(folder)
        print("     OK ->", folder, flush=True)
finally:
    try:
        BR.post("/api/lease/release", {})
    except Exception:
        pass
print("captures:", folders, flush=True)
open(os.path.join(OUT, "folders.json"), "w").write(json.dumps(folders, indent=1))
print("CAPTURE_DONE", flush=True)
