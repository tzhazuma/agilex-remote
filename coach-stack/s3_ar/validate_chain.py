"""几何链端到端验证（用真机手眼标定的原始采样数据）。

链条：FK(关节角) · T_link6←cam · solvePnP(K, dist)

验证逻辑：
  标定时标定板是**固定不动**的，机器人手臂在 20 个不同姿态下拍它。
  所以对每一个姿态：
    1. 从 pose*_status.json 取该姿态的真实关节角
    2. FK 得 T_base_link←link6，乘手眼解得 T_base_link←cam
    3. 在 pose*_cam2.jpg 里检测标定板上的 ArUco（marker 23），solvePnP 得相机系位姿
    4. 用第 2 步的变换把它换算回 base_link
  如果整条链是对的，**20 个姿态算出来的板位置应该彼此一致**，
  并且与手眼解里存下的 fixed_marker_in_base_translation_mean_m 相符。

这是对「FK + 手眼 + 内参 + 畸变」整条链的独立检验，不依赖任何新假设。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "shadow_planner" / "assets"))
sys.path.insert(0, str(ROOT / "shadow_planner"))
from piper_kinematics import PiperKinematics  # noqa: E402


def imread_safe(path: Path):
    """cv2.imread 在 Windows 上无法打开非 ASCII 路径，改走 imdecode。"""
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def make_detector(dict_id_name="DICT_4X4_50"):
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, dict_id_name))
    params = cv2.aruco.DetectorParameters()
    if hasattr(cv2.aruco, "ArucoDetector"):
        return cv2.aruco.ArucoDetector(dictionary, params)
    return None  # 老接口走 detectMarkers


def detect(img, dict_id_name="DICT_4X4_50", wanted=None):
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    det = make_detector(dict_id_name)
    if det is not None:
        corners, ids, _ = det.detectMarkers(gray)
    else:
        dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, dict_id_name))
        corners, ids, _ = cv2.aruco.detectMarkers(gray, dictionary)
    if ids is None:
        return None
    out = {}
    for c, i in zip(corners, ids.flatten()):
        out[int(i)] = c.reshape(4, 2).astype(float)
    if wanted is not None and int(wanted) not in out:
        return None
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--capture-dir", type=Path,
                    default=ROOT / "realtest-20261129" / "handeye-capture")
    ap.add_argument("--arm", choices=["left", "right"], default="left")
    ap.add_argument("--marker-id", type=int, default=23)
    ap.add_argument("--marker-side", type=float, default=0.0425)
    ap.add_argument("--dict", default="DICT_4X4_50")
    ap.add_argument("--out", type=Path, default=HERE / "runs" / "chain_validation.json")
    ap.add_argument("--pose-table", type=Path, default=None,
                    help="JSON: {pose: [j1..j6]}，覆盖 status.json 里的关节角")
    args = ap.parse_args()

    he_file = ("right_handeye_solution.json" if args.arm == "right" else "handeye_solution.json")
    he = json.loads((ROOT / "realtest-20261129" / he_file).read_text(encoding="utf-8"))
    T_link6_cam = np.asarray(he["camera_to_link6"], dtype=float)
    geo = json.loads((ROOT / "kimi-harness" / "geometry.json").read_text(encoding="utf-8"))
    cam_key = "0" if args.arm == "right" else "2"
    K = np.asarray(geo["cameras"][cam_key]["K"], dtype=float)
    dist = np.asarray(geo["cameras"][cam_key]["dist"], dtype=float)
    kin = PiperKinematics(ROOT / "shadow_planner" / "assets" / "piper_description.urdf")

    # obj 点的顺序必须与 OpenCV ArUco 角点顺序一致（TL,TR,BR,BL，y 向下），
    # 否则 IPPE_SQUARE 会给出「标记跑到相机背后」的垃圾解（重投影误差 ~90 px）。
    half = args.marker_side / 2.0
    objp = np.array([[-half, half, 0], [half, half, 0],
                     [half, -half, 0], [-half, -half, 0]], dtype=np.float32)

    pose_table = None
    if args.pose_table is not None:
        pose_table = json.loads(args.pose_table.read_text(encoding="utf-8"))["poses"]

    rows = []
    import glob as _glob
    status_files = sorted(set(list(args.capture_dir.glob("pose*_status.json"))
                               + list(args.capture_dir.glob("p*_status.json"))))
    for status_path in status_files:
        name = status_path.name.replace("_status.json", "")
        img_path = args.capture_dir / f"{name}_cam{cam_key}.jpg"
        if not img_path.exists():
            alt = args.capture_dir / f"{name.replace('pose', 'p', 1)}_cam{cam_key}.jpg"
            if alt.exists():
                img_path = alt
        if not img_path.exists():
            continue
        st = json.loads(status_path.read_text(encoding="utf-8"))
        arm = st.get("arm") or {}
        joints = arm.get("joints_deg")
        if pose_table is not None and name in pose_table:
            joints = pose_table[name]
        if not joints:
            continue
        img = imread_safe(img_path)
        if img is None:
            rows.append({"pose": name, "status": "image_unreadable"})
            continue
        corners = detect(img, args.dict, wanted=args.marker_id)
        if corners is None:
            rows.append({"pose": name, "status": "marker_not_found"})
            continue
        c = corners[args.marker_id].reshape(4, 1, 2).astype(np.float32)
        # 注意：SOLVEPNP_IPPE_SQUARE 对 ArUco 平面方块会给出错误解（z 为负、标记跑到
        # 相机背后，重投影误差 ~90 px）。IPPE / AP3P / SQPNP 的重投影误差是 0.05 px。
        ok, rvec, tvec = cv2.solvePnP(objp, c, K, dist, flags=cv2.SOLVEPNP_IPPE)
        if not ok:
            rows.append({"pose": name, "status": "pnp_failed"})
            continue
        R_cam_marker = cv2.Rodrigues(rvec)[0]
        T_cam_marker = np.eye(4)
        T_cam_marker[:3, :3] = R_cam_marker
        T_cam_marker[:3, 3] = tvec.flatten()

        q = np.radians(np.asarray(joints, dtype=float))
        T_base_link_link6 = kin.fk(q)
        T_base_link_cam = T_base_link_link6 @ T_link6_cam
        T_base_marker = T_base_link_cam @ T_cam_marker

        reproj, _ = cv2.projectPoints(objp, rvec, tvec, K, dist)
        reproj_err = float(np.mean(np.linalg.norm(reproj.reshape(4, 2) - c.reshape(4, 2), axis=1)))

        rows.append({
            "pose": name,
            "status": "ok",
            "joints_deg": [round(float(x), 3) for x in joints],
            "marker_base_xyz": [round(float(x), 5) for x in T_base_marker[:3, 3]],
            "marker_cam_xyz": [round(float(x), 5) for x in T_cam_marker[:3, 3]],
            "reproj_err_px": round(reproj_err, 3),
            "dist_to_cam_m": round(float(np.linalg.norm(T_cam_marker[:3, 3])), 4),
        })

    ok_rows = [r for r in rows if r.get("status") == "ok"]
    summary = {"arm": args.arm, "marker_id": args.marker_id,
               "poses_total": len(rows), "poses_ok": len(ok_rows),
               "poses_failed": [r["pose"] + ":" + r["status"] for r in rows if r.get("status") != "ok"]}
    if ok_rows:
        P = np.array([r["marker_base_xyz"] for r in ok_rows])
        mean = P.mean(axis=0)
        spread = np.linalg.norm(P - mean, axis=1)
        stored = he.get("fixed_marker_in_base_translation_mean_m")
        summary.update({
            "marker_base_mean": [round(float(x), 5) for x in mean],
            "marker_base_spread_mm": {
                "mean": round(float(spread.mean() * 1000), 3),
                "max": round(float(spread.max() * 1000), 3),
                "std_mm": [round(float(x * 1000), 3) for x in P.std(axis=0)],
            },
            "stored_in_handeeye_solution": stored,
            "deviation_from_stored_mm": (round(float(np.linalg.norm(mean - np.asarray(stored)) * 1000), 3)
                                         if stored else None),
            "mean_reproj_err_px": round(float(np.mean([r["reproj_err_px"] for r in ok_rows])), 3),
        })
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, ensure_ascii=False),
                        encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
