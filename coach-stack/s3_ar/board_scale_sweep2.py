#!/usr/bin/env python3
"""标定板尺寸扫描 + 手眼重解（2026-12-10 实验用版本）。

用途
----
这块标定板是**打印件**，真实 marker 边长与格距未知；既有的
solve_new_board_handeye.py 把板参数硬编码成 square_mm=70 / marker_mm=40
并做严格校验，因此对这块板必然解错。

本脚本对一批候选 (marker_len, marker_separation)：
  1. 用候选尺寸重新检测每张腕部图像、重新 solvePnP 得到板位姿；
  2. 把 solve_new_board_handeye.py 里那条硬编码板校验打补丁去掉，
     生成 solve_relaxed.py；
  3. 用 cv2.calibrateHandEye(PARK) 重解，并做留一交叉验证（LOO）；
  4. 汇总 RMSE / mean LOO / min / max，写 csv。

判据是 **mean LOO**：留一法把某个位姿完全排除后，用其余位姿解出的手眼
去预测被留出的板心位置，误差即米制绝对定位误差的量级。

运行方式（在机器人上；只读图像与 metric，不产生任何运动）
--------------------------------------------------------
    ssh agilex@<robot> 'python3 /tmp/board_scale_sweep2.py /tmp/board_caps9'
    # 输出 /tmp/scale_sweep2.csv

结果（12 组采集）最好一档：undistort + marker 36 mm + 格距 61 mm，
mean LOO ≈ 75 mm——可以用于旋转校验，不能用于米制绝对定位。
注意：不同 OpenCV 版本的检测/PnP 细节会让绝对 LOO 有数十 mm 级差异，
所以结论以同一环境、同一批采集内**横向比较**为准，不要跨环境比绝对值。

环境变量
--------
BOARD_CAPS_DEFAULT     默认采集根目录（默认 /tmp/board_caps9）
BOARD_HARNESS_ROOT     含 kinematics/ 的 onboard_snapshot 目录
BOARD_SOLVE_SRC        原始 solve_new_board_handeye.py 路径
BOARD_VERIFY_SRC       同目录的 verify_handeye_capture.py
BOARD_GEOMETRY         相机内参 json（默认 /home/agilex/tpose_assist/kimi_harness/geometry.json）
BOARD_SWEEP_WORK       扫描用的临时工作目录（默认 /tmp/sweep_work）
BOARD_SWEEP_CSV        输出 csv（默认 /tmp/scale_sweep2.csv）
"""
import os, sys, json, subprocess, shutil
import cv2, numpy as np

CAPS = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("BOARD_CAPS_DEFAULT",
                                                           "/tmp/board_caps9")
ROOT = os.environ.get(
    "BOARD_HARNESS_ROOT",
    "/home/agilex/tpose_assist/board_harness_r01/releases/"
    "20261130T054655-dgbEuJMA/assets/calibration/onboard_snapshot")
SOLVE_SRC = os.environ.get(
    "BOARD_SOLVE_SRC",
    "/home/agilex/tpose_assist/deploy_20261119_1755/offline_review/"
    "board_profiles_20261123/solve_new_board_handeye.py")
VERIFY_SRC = os.environ.get(
    "BOARD_VERIFY_SRC",
    os.path.join(os.path.dirname(SOLVE_SRC), "verify_handeye_capture.py"))
GEO_PATH = os.environ.get("BOARD_GEOMETRY",
                          "/home/agilex/tpose_assist/kimi_harness/geometry.json")
WORK = os.environ.get("BOARD_SWEEP_WORK", "/tmp/sweep_work")
CSV_OUT = os.environ.get("BOARD_SWEEP_CSV", "/tmp/scale_sweep2.csv")
SOLVE = "/tmp/solve_relaxed.py"
FOLDERS = sorted([os.path.join(CAPS, d) for d in os.listdir(CAPS)
                  if d.startswith("cap_") and os.path.isdir(os.path.join(CAPS, d))
                  and os.path.exists(os.path.join(CAPS, d, "metric.json"))])

src = open(SOLVE_SRC, encoding="utf-8").read()
old = """        if metric['board'] != {'name': 'replacement', 'squares': [7, 7],
                               'dictionary': 'DICT_4X4_50', 'square_mm': 70., 'marker_mm': 40.}:
            raise ValueError('Board specification mismatch')"""
new = """        if (metric['board'].get('name') != 'replacement'
                or metric['board'].get('squares') != [7, 7]
                or metric['board'].get('dictionary') != 'DICT_4X4_50'):
            raise ValueError('Board specification mismatch')"""
assert old in src
open(SOLVE, "w", encoding="utf-8").write(src.replace(old, new))
shutil.copy(VERIFY_SRC, "/tmp/verify_handeye_capture.py")

geo = json.load(open(GEO_PATH))
K2 = np.asarray(geo["cameras"]["2"]["K"], dtype=float)
K0 = np.asarray(geo["cameras"]["0"]["K"], dtype=float)
D2 = np.asarray(geo["cameras"]["2"]["dist"], dtype=float)
D0 = np.asarray(geo["cameras"]["0"]["dist"], dtype=float)
# 去畸变后重投影到同一焦距、但主点取图像中心的理想针孔模型。
# 主点与工厂值 (322.41, 214.13) 不同，是为了避免畸变校正后的有效视场偏移。
NEW_K = np.array([[486.9626, 0.0, 320.0], [0.0, 486.9626, 240.0], [0.0, 0.0, 1.0]])

FLAG = getattr(cv2, "solvePnP_SOLVEPNP_ITERATIVE", None)
if FLAG is None:
    FLAG = cv2.SOLVEPNP_ITERATIVE
SOLVEPNPR = getattr(cv2, "SOLVEPNP_ITERATIVE", 0)


def detect(path, marker_len, sep, K, dist, undistort):
    img = cv2.imread(path)
    if img is None:
        return None, 0
    if undistort:
        img = cv2.undistort(img, K, dist, None, NEW_K)
        K = NEW_K
        dist = np.zeros(5)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if hasattr(cv2.aruco, "ArucoDetector"):
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        det = cv2.aruco.ArucoDetector(d, cv2.aruco.DetectorParameters())
        corners, ids, _ = det.detectMarkers(gray)
        board = cv2.aruco.GridBoard((7, 7), marker_len, sep, d)
    else:
        d = cv2.aruco.Dictionary_get(cv2.aruco.DICT_4X4_50)
        p = cv2.aruco.DetectorParameters_create()
        corners, ids, _ = cv2.aruco.detectMarkers(gray, d, parameters=p)
        board = cv2.aruco.GridBoard_create(7, 7, marker_len, sep, d)
    if ids is None or len(ids) < 1:
        return None, 0
    obj, imgp = [], []
    for c, i in zip(corners, ids.flatten()):
        obj.append(board.objPoints[i])
        imgp.append(c.reshape(4, 2))
    obj = np.concatenate(obj, axis=0).astype(np.float32)
    imgp = np.concatenate(imgp, axis=0).astype(np.float32)
    ok, rvec, tvec = cv2.solvePnP(obj, imgp, K, dist, flags=SOLVEPNPR)
    if not ok:
        return None, len(ids)
    R, _ = cv2.Rodrigues(rvec)
    return {"rotation_matrix": R.tolist(),
            "translation_m": [float(x) for x in tvec.flatten()]}, len(ids)


rows = []
cands = []
for marker in (0.034, 0.036, 0.0387, 0.041, 0.043):
    for pitch in (0.058, 0.060, 0.061, 0.062, 0.065):
        sep = pitch - marker
        if sep <= 0.004:
            continue
        cands.append((marker, sep, pitch))
for undistort in (True, False):
    for (marker, sep, pitch) in cands:
        if os.path.exists(WORK):
            shutil.rmtree(WORK)
        shutil.copytree(CAPS, WORK)
        ok_all = True
        for folder in FOLDERS:
            sub = os.path.join(WORK, os.path.basename(folder))
            mfile = os.path.join(sub, "metric.json")
            metric = json.load(open(mfile))
            bl, nl = detect(os.path.join(sub, "left_wrist.jpg"), marker, sep, K2, D2, undistort)
            br, nr = detect(os.path.join(sub, "right_observer.jpg"), marker, sep, K0, D0, undistort)
            if bl is None or br is None:
                ok_all = False
                break
            metric["views"]["left_wrist"]["board_to_color_camera"] = bl
            metric["views"]["right_observer"]["board_to_color_camera"] = br
            # 与 BR.BOARD 的字段语义保持一致：square_mm = 格距，marker_mm = marker 边长。
            # 放宽后的 solver 只校验 name/squares/dictionary，这两个数值不参与解算。
            metric["board"] = {"name": "replacement", "squares": [7, 7],
                               "dictionary": "DICT_4X4_50",
                               "square_mm": round(pitch * 1000, 3),
                               "marker_mm": round(marker * 1000, 3)}
            json.dump(metric, open(mfile, "w"), ensure_ascii=False, indent=1)
        if not ok_all:
            continue
        out = "/tmp/sweep_out.json"
        if os.path.exists(out):
            os.remove(out)
        proc = subprocess.run([sys.executable, SOLVE, "--root", ROOT,
                               "--captures"] + [os.path.join(WORK, os.path.basename(f))
                                                for f in FOLDERS] +
                              ["--output", out],
                              capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            continue
        res = json.load(open(out))
        loo = [f.get("center_error_mm") for f in res["leave_one_out"] if "center_error_mm" in f]
        if not loo:
            continue
        rows.append({"undistort": undistort, "marker_mm": marker * 1000,
                     "sep_mm": sep * 1000, "pitch_mm": pitch * 1000,
                     "rmse_mm": res["board_center_fit_rmse_mm"],
                     "mean_loo_mm": sum(loo) / len(loo), "max_loo_mm": max(loo),
                     "min_loo_mm": min(loo),
                     "rot_sv": res.get("relative_rotation_singular_values_rad"),
                     "observer_span_mm": res.get("observer_center_span_mm")})
        r = rows[-1]
        print("undist=%s marker=%.1f sep=%.1f pitch=%.1f | rmse=%.1f meanLOO=%.1f "
              "minLOO=%.1f maxLOO=%.1f" %
              (r["undistort"], r["marker_mm"], r["sep_mm"], r["pitch_mm"],
               r["rmse_mm"], r["mean_loo_mm"], r["min_loo_mm"], r["max_loo_mm"]), flush=True)

rows.sort(key=lambda r: r["mean_loo_mm"])
with open(CSV_OUT, "w") as fh:
    fh.write("undistort,marker_mm,sep_mm,pitch_mm,rmse_mm,mean_loo_mm,min_loo_mm,max_loo_mm\n")
    for r in rows:
        fh.write("%s,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f\n" %
                 (r["undistort"], r["marker_mm"], r["sep_mm"], r["pitch_mm"],
                  r["rmse_mm"], r["mean_loo_mm"], r["min_loo_mm"], r["max_loo_mm"]))
print("\n=== 最优 8 组 ===", flush=True)
for r in rows[:8]:
    print(json.dumps(r, ensure_ascii=False), flush=True)
print("SWEEP2_DONE", flush=True)
