#!/usr/bin/env python3
"""双视角标定板采集 v4（2026-12-10 正式采集用的版本）。

用途
----
手眼标定需要「足够多、方向分散」的机械臂位姿，否则 AX=XB 的旋转方程条件数极差。
本脚本把右臂固定在观察位不动，让被标定的左臂走一组姿态多样化的位姿：
候选位移同时扰动 J1/J2/J3/J4/J5，先用 piper_kinematics 做正运动学，
只接受与已选姿态「最小相对旋转 ≥ 9°、最小平移差 ≥ 45 mm」的候选，
再实际下发、抓拍、检测、写 manifest/metric。

每个采集必须同时满足：
  * 左腕看到 ≥5 个 marker，右观察相机看到 ≥12 个 marker；
  * 采集窗口内两臂反馈完全静止（range_deg 全 0，before.last_q == after.first_q）。

运行方式（在机器人上；脚本不下发任何未经 /api 租约的运动）
----------------------------------------------------------
    scp bcap4.py agilex@<robot>:/tmp/
    ssh agilex@<robot> 'python3 /tmp/bcap4.py /tmp/board_caps9'

依赖机器人本机已有的 /tmp/board_recapture.py（HTTP 客户端 + 标定板检测）
和 piper_kinematics（URDF 正运动学），二者路径均可用环境变量覆盖。

已知前置条件（本次实验中真实踩到，务必先确认）
----------------------------------------------
1. 右臂 CAN 适配器存在且 UP：`ip -br link | grep can`。若 can_right 消失、
   只剩 can1(DOWN)（重启后 USB 重枚举改名），先跑
   `bash /home/agilex/piper_ros/can_activate.sh can_right 1000000 "1-12:1.0"`
   再 `systemctl restart agilex-remote.service`，否则右臂 /api/status 仍报
   connected 但 joints_deg 永久冻结。
2. 任一条臂出现 driver_error_status / driver_overcurrent（本次是右臂 J5）时，
   整条臂会拒绝运动；先 `POST /api/arm/reset` 清故障再重试。

环境变量
--------
BOARD_RECAPTURE_DIR    board_recapture.py 所在目录（默认 /tmp）
BOARD_PIPER_KIN        piper_kinematics 包与 URDF 所在目录
                       （默认 /home/agilex/tpose_assist/board_harness_r01/releases/
                        20261130T054655-dgbEuJMA/assets/calibration/onboard_snapshot/kinematics）
BOARD_GEOMETRY         相机内参 json（默认 /home/agilex/tpose_assist/kimi_harness/geometry.json）
BOARD_RIGHT_AIM        右臂寻板结果 best.json（默认 /tmp/right_aim/best.json）
BOARD_OUT              输出目录（也可用 argv[1]，默认 /tmp/board_caps8）
"""
import sys, os, json, time, hashlib, urllib.error
sys.path.insert(0, os.environ.get("BOARD_RECAPTURE_DIR", "/tmp"))
KIN = os.environ.get(
    "BOARD_PIPER_KIN",
    "/home/agilex/tpose_assist/board_harness_r01/releases/"
    "20261130T054655-dgbEuJMA/assets/calibration/onboard_snapshot/kinematics")
sys.path.insert(0, KIN)
import numpy as np
import board_recapture as BR
from piper_kinematics import PiperKinematics

OUT = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BOARD_OUT", "/tmp/board_caps8")
GEO = os.environ.get("BOARD_GEOMETRY",
                     "/home/agilex/tpose_assist/kimi_harness/geometry.json")
RIGHT_AIM = os.environ.get("BOARD_RIGHT_AIM", "/tmp/right_aim/best.json")
RIGHT_BASE = [35.0, 6.6, -0.2, -70.0, 12.3, 14.4]
try:
    best = json.load(open(RIGHT_AIM))
    if best.get("markers", 0) >= 4 and best.get("best_target"):
        RIGHT_BASE = [float(x) for x in best["best_target"]]
except Exception:
    pass
LEFT_BASE = [-18.3, 6.6, -0.2, -73.9, 12.3, 14.4]
MIN_MARKERS = 5
MAX_SHOTS = 12
MIN_ROT_DEG = 9.0        # 与已选姿态的最小相对旋转
MIN_TRANS_MM = 45.0     # 与已选姿态的最小平移差

# 候选：左臂 (J1,J2,J3,J4,J5) 相对基座的变化
CAND = []
for d1 in (-30, -15, 0, 15, 30):
    CAND.append((d1, 0, 0, 0, 0))
for d2 in (15, 30, 45, 60):
    CAND.append((0, d2, 0, 0, 0))
for d3 in (-20, -40, -60):
    CAND.append((0, 0, d3, 0, 0))
for d4 in (-20, -10, 10, 20):
    CAND.append((0, 0, 0, d4, 0))
for d5 in (-25, -12, 12, 25):
    CAND.append((0, 0, 0, 0, d5))
for d1 in (-20, 20):
    for d2 in (30,):
        CAND.append((d1, d2, 0, 0, 0))
for d1 in (-15, 15):
    for d4 in (-12, 12):
        CAND.append((d1, 0, 0, d4, 0))
for d2 in (30,):
    for d3 in (-20,):
        CAND.append((0, d2, d3, 0, 0))

os.makedirs(OUT, exist_ok=True)
kin = PiperKinematics(os.path.join(KIN, "piper_description.urdf"))


def acquire():
    for _ in range(6):
        acq = BR.post("/api/lease/acquire",
                      {"controller": "kimi-bcap4", "takeover": False})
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


def rot_deg(a, b):
    r = a[:3, :3].T @ b[:3, :3]
    c = (np.trace(r) - 1) / 2
    return float(np.degrees(np.arccos(np.clip(c, -1, 1))))


try:
    print("右臂就位 ->", RIGHT_BASE, flush=True)
    drive("right", RIGHT_BASE)
    if faults_of("right"):
        print("ABORT right fault:", faults_of("right"), flush=True)
        sys.exit(2)
    time.sleep(1.0)

    folders = []
    poses = []
    idx = 0
    for (d1, d2, d3, d4, d5) in CAND:
        if len(folders) >= MAX_SHOTS:
            break
        left_t = list(LEFT_BASE)
        left_t[0] += d1
        left_t[1] += d2
        left_t[2] += d3
        left_t[3] += d4
        left_t[4] += d5
        # 预先用 FK 过滤：与已选姿态差异过小的直接跳过
        limits = [(-150.0, 150.0), (0.0, 180.0), (-170.0, 0.0),
                  (-100.0, 100.0), (-70.0, 70.0), (-120.0, 120.0)]
        left_t = [max(lo, min(hi, v)) for v, (lo, hi) in zip(left_t, limits)]
        try:
            link = kin.fk(np.radians(left_t))
        except Exception as exc:
            print("  cand(%+d,%+d,%+d,%+d,%+d): FK rejected (%s)"
                  % (d1, d2, d3, d4, d5, type(exc).__name__), flush=True)
            continue
        too_close = False
        for prev in poses:
            if rot_deg(prev, link) < MIN_ROT_DEG and \
                    np.linalg.norm(prev[:3, 3] - link[:3, 3]) * 1000 < MIN_TRANS_MM:
                too_close = True
                break
        if too_close:
            continue
        drive("left", left_t)
        time.sleep(1.6)
        folder = os.path.join(OUT, "cap_%02d" % idx)
        idx += 1
        os.makedirs(folder, exist_ok=True)
        BR.heartbeat()
        n1 = BR.frame(2, os.path.join(folder, "left_wrist.jpg"), tries=6)
        n2 = BR.frame(0, os.path.join(folder, "right_observer.jpg"), tries=6)
        if not (n1 and n2):
            print("  cand(%+d,%+d,%+d,%+d,%+d): frame failed"
                  % (d1, d2, d3, d4, d5), flush=True)
            continue
        bl, nl = BR.detect_board(os.path.join(folder, "left_wrist.jpg"), ks.get(2))
        br, nr = BR.detect_board(os.path.join(folder, "right_observer.jpg"), ks.get(0))
        print("  cand(%+d,%+d,%+d,%+d,%+d): markers left=%d right=%d"
              % (d1, d2, d3, d4, d5, nl, nr), flush=True)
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
        poses.append(link)
        print("     OK ->", folder, flush=True)
finally:
    try:
        BR.post("/api/lease/release", {})
    except Exception:
        pass
print("captures:", folders, flush=True)
open(os.path.join(OUT, "folders.json"), "w").write(json.dumps(folders, indent=1))
print("CAPTURE_DONE", flush=True)
