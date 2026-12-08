"""S3 — 真实相机帧 + 虚拟人 AR 合成（胶囊替身版）。

目的：把一个**位置已知**的虚拟人按真实相机几何叠进真机拍到的画面，
让感知栈在「有真值」的前提下跑一遍，量化检测/定位误差。
全程离线：不连机器人、不发任何控制指令。

几何链（在**臂基座系 base_link** 内闭合，不需要机身安装外参）：

    T_base_link←cam = FK(base_link→link6) · T_link6←cam

  FK              piper_kinematics.py（URDF SHA256 校验）
  T_link6←cam     手眼标定解（realtest-20261129/*.json）
  K / dist        DaBai DC1 工厂值（kimi-harness/geometry.json）

渲染：对人体胶囊链用**光线-球**求交（每段胶囊离散成若干球），
逐像素取最近命中，天然带**深度排序**，虚拟人前方遮挡正确。
输出：合成图 + 虚拟人深度图 + 真值 JSON（3D 关节 + 投影像素）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "shadow_planner" / "assets"))
sys.path.insert(0, str(ROOT / "shadow_planner"))

from piper_kinematics import PiperKinematics  # noqa: E402
from pointing_planner import (standing_person, squat_person,  # noqa: E402
                              HumanModel, PlannerConfig)


# ------------------------------------------------------------------ 相机链

def load_camera_chain(arm: str, joints_deg, root: Path):
    """返回 K, dist, T_base_link<-cam, T_base_link<-link6, FK矩阵。"""
    kin = PiperKinematics(root / "shadow_planner" / "assets" / "piper_description.urdf")
    q = np.radians(np.asarray(joints_deg, dtype=float))
    T_base_link_link6 = kin.fk(q)

    he_file = ("right_handeye_solution.json" if arm == "right" else "handeye_solution.json")
    he = json.loads((root / "realtest-20261129" / he_file).read_text(encoding="utf-8"))
    T_link6_cam = np.asarray(he["camera_to_link6"], dtype=float)

    geo = json.loads((root / "kimi-harness" / "geometry.json").read_text(encoding="utf-8"))
    cam_key = "0" if arm == "right" else "2"
    K = np.asarray(geo["cameras"][cam_key]["K"], dtype=float)
    dist = np.asarray(geo["cameras"][cam_key]["dist"], dtype=float)

    T_base_link_cam = T_base_link_link6 @ T_link6_cam
    return K, dist, T_base_link_cam, T_base_link_link6, he


# ------------------------------------------------------------------ 人体放置

def human_joints_local(pose: str):
    return standing_person() if pose == "standing" else squat_person()


def _person_frame(to_cam_vec):
    """由「指向相机」的水平向量构造人体局部系：x=前, y=左, z=上。"""
    fwd = np.asarray(to_cam_vec, dtype=float).copy()
    fwd[2] = 0.0
    n = np.linalg.norm(fwd)
    if n < 1e-6:
        raise ValueError("人与相机水平方向重合，无法定向")
    fwd = fwd / n
    up = np.array([0.0, 0.0, 1.0])
    left = np.cross(up, fwd)
    left /= np.linalg.norm(left)
    return np.column_stack([fwd, left, up])


def place_person_floor(T_base_link_cam, joints_local, distance_m, arm_base_height_m):
    """把虚拟人放在**相机地面投影点前方 distance_m** 的地面上，面朝相机。

    base_link 的 z 轴朝上（joint1 绕 z 转），臂基座原点在肩关节，
    地面在 base_link 系的 z = -arm_base_height_m。
    """
    R = T_base_link_cam[:3, :3]
    C = T_base_link_cam[:3, 3]
    axis = R @ np.array([0.0, 0.0, 1.0])          # 相机光轴（在 base_link 系）
    z_floor = -arm_base_height_m
    if axis[2] >= -1e-6:
        raise ValueError("相机光轴不朝下，无法判定地面朝向；请用 camera 模式")
    horiz = axis - np.array([0.0, 0.0, axis[2]])
    hdir = horiz / np.linalg.norm(horiz)         # 相机水平视向
    cam_ground = np.array([C[0], C[1], z_floor])  # 相机的地面投影
    center = cam_ground + hdir * distance_m       # 人体脚所在地面点
    Rp = _person_frame(C - center)
    out = {k: (center + Rp @ np.asarray(v, dtype=float)).tolist()
           for k, v in joints_local.items()}
    return out, center, Rp


def place_person_camera(T_base_link_cam, K, joints_local, u, v,
                        arm_base_height_m=1.05, pelvis_height_m=0.95):
    """把虚拟人放在**地面上**，使其骨盆投影到像素 (u, v)。

    人站在地面是一个强约束：给定骨盆的像素，射线与地面/骨盆高度平面相交，
    骨盆的 3D 位置就被唯一确定（深度是结果，不是输入）。
    这样合成出来的人和机器人世界的地面是一致的，下游的
    「脚落在地面」类推理（例如单目 3D 定位）才有意义。

    早先的版本把骨盆放在「像素+指定深度」处，人会浮在地面以下，
    与任何「人站在地上」的假设矛盾 —— 已废弃。
    """
    ray_cam = np.linalg.inv(K) @ np.array([float(u), float(v), 1.0])
    ray_cam = ray_cam / np.linalg.norm(ray_cam)
    ray_base = T_base_link_cam[:3, :3] @ ray_cam
    cam = T_base_link_cam[:3, 3]
    pelvis_z = -arm_base_height_m + pelvis_height_m
    if ray_base[2] >= -1e-6:
        raise ValueError("该像素的射线不朝下，无法解出站在地面上的位置")
    t = (cam[2] - pelvis_z) / (-ray_base[2])
    pelvis_base = cam + ray_base * t
    C = T_base_link_cam[:3, 3]
    Rp = _person_frame(C - pelvis_base)
    local = np.asarray(joints_local["pelvis"], dtype=float)
    out = {k: (pelvis_base + Rp @ (np.asarray(val, dtype=float) - local)).tolist()
           for k, val in joints_local.items()}
    return out, pelvis_base, Rp


# ------------------------------------------------------------------ 渲染

def capsules_from_joints(joints: dict, cfg: PlannerConfig):
    """由关节生成胶囊链：(a, b, radius)，单位与 joints 相同。"""
    j = {k: np.asarray(v, dtype=float) for k, v in joints.items()}
    caps = []

    def seg(a, b, r):
        if a in j and b in j:
            caps.append((j[a], j[b], r))

    seg("pelvis", "neck", cfg.body_radius_m)
    seg("pelvis", "shoulder_mid", cfg.body_radius_m * 0.9)
    for side in ("left", "right"):
        seg(f"{side}_shoulder", f"{side}_elbow", cfg.limb_radius_m)
        seg(f"{side}_elbow", f"{side}_wrist", cfg.limb_radius_m)
        seg(f"{side}_hip", f"{side}_knee", cfg.limb_radius_m * 1.2)
        seg(f"{side}_knee", f"{side}_ankle", cfg.limb_radius_m)
    caps.append((j["neck"], j["head"], cfg.head_radius_m))
    return caps


def capsule_spheres(caps, spheres_per_segment=10):
    """把胶囊段离散成球（中心 + 半径）。"""
    S, R = [], []
    for a, b, r in caps:
        for k in range(spheres_per_segment):
            t = k / max(1, spheres_per_segment - 1)
            S.append(a + (b - a) * t)
            R.append(r)
    return np.asarray(S, dtype=float), np.asarray(R, dtype=float)


def render_person(shape, K, spheres_cam, radii, light_dir=np.array([0.3, -0.4, -0.8]),
                   base_color=np.array([70, 110, 190], dtype=float)):
    """逐像素光线-球求交，返回 (mask, depth, shaded_bgr)。

    depth 是相机系 z（米）；未命中为 inf。
    """
    H, W = shape[:2]
    fx, fy = K[0, 0], K[1, 1]
    cx, cy = K[0, 2], K[1, 2]
    us, vs = np.meshgrid(np.arange(W, dtype=np.float32),
                         np.arange(H, dtype=np.float32))
    dirs = np.stack([(us - cx) / fx, (vs - cy) / fy, np.ones_like(us)], axis=-1)
    dirs /= np.linalg.norm(dirs, axis=-1, keepdims=True)
    dirs = dirs.reshape(-1, 3)

    mask = np.zeros(H * W, dtype=bool)
    depth = np.full(H * W, np.inf, dtype=np.float32)
    nrm = np.zeros((H * W, 3), dtype=np.float32)

    C = spheres_cam.shape[0]
    chunk = 4096
    for s in range(0, H * W, chunk):
        e = min(s + chunk, H * W)
        d = dirs[s:e]                                  # (n,3) 单位方向，射线原点在相机中心
        oc = spheres_cam[None, :, :]                    # (1,C,3) 球心（相机系）
        # |t*d - c|^2 = r^2  ->  t^2 - 2(d.c)t + (|c|^2 - r^2) = 0
        dot = np.einsum("ncj,nj->nc", oc, d)
        b = -2.0 * dot
        c = np.einsum("ncj,ncj->nc", oc, oc) - radii[None, :] ** 2
        disc = b * b - 4.0 * c
        hit = disc > 0
        sq = np.sqrt(np.maximum(disc, 0.0))
        t0 = (-b - sq) / 2.0
        t1 = (-b + sq) / 2.0
        t = np.where(t0 > 1e-4, t0, t1)
        t = np.where(hit & (t > 1e-4), t, np.inf)
        ti = np.argmin(t, axis=1)
        rows = np.arange(e - s)
        tmin = t[rows, ti]
        valid = np.isfinite(tmin)
        if not valid.any():
            continue
        hit_idx = np.where(valid)[0]
        bi = ti[hit_idx]
        p = d[hit_idx] * tmin[hit_idx][:, None] + spheres_cam[bi]
        n = (p - spheres_cam[bi]) / radii[bi][:, None]
        # 相机系 z 深度
        zc = p[:, 2]
        take = zc < depth[s + hit_idx]
        idx = s + hit_idx[take]
        depth[idx] = zc[take]
        nrm[idx[take]] = n[take]
        mask[idx] = True

    depth = depth.reshape(H, W)
    mask = mask.reshape(H, W)
    nrm = nrm.reshape(H, W, 3)

    light = np.asarray(light_dir, dtype=float)
    light = light / np.linalg.norm(light)
    lam = np.clip(np.einsum("ijk,k->ij", nrm, light), 0.0, 1.0)
    shade = 0.35 + 0.65 * lam
    color = base_color[None, None, :] * shade[:, :, None]
    return mask, depth, np.clip(color, 0, 255).astype(np.uint8)


def project_points(pts_cam, K):
    """相机系 3D -> 像素（无畸变，无人脸模型假设）。"""
    z = pts_cam[:, 2]
    x = K[0, 0] * pts_cam[:, 0] / z + K[0, 2]
    y = K[1, 1] * pts_cam[:, 1] / z + K[1, 2]
    return np.stack([x, y], axis=1), z


def imwrite_safe(path: Path, img, ext: str = ".jpg") -> bool:
    """OpenCV 的 imwrite 在 Windows 上遇到非 ASCII 路径会静默失败，改走 imencode。"""
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        return False
    Path(path).write_bytes(buf.tobytes())
    return True


def gripper_fingertips_base(T_base_link_link6, finger_len_m, grip_half_width_m=0.018):
    """由 link6 位姿算夹爪两指尖在 base_link 系的位置。

    工具轴 = link6 局部 -Y（piper_kinematics 的工具轴推导）；
    指尖沿工具轴伸出 finger_len，横向分开 ±grip_half_width。
    """
    R = T_base_link_link6[:3, :3]
    t = T_base_link_link6[:3, 3]
    tool = -R[:, 1]                       # 局部 -Y 在 base_link 系
    lateral = R[:, 0]                     # 局部 +X 作为横向
    mid = t + tool * finger_len_m
    return np.stack([mid + lateral * grip_half_width_m,
                     mid - lateral * grip_half_width_m]), mid, tool


# ------------------------------------------------------------------ 自检

def self_check(joints_base, mask, K, T_base_link_cam, tol_px=6):
    """回投检验：每个关节的投影像素必须落在渲染出的虚拟人掩膜内。"""
    T_cam_base = np.linalg.inv(T_base_link_cam)
    names = list(joints_base.keys())
    P = np.asarray([joints_base[n] for n in names], dtype=float)
    P_cam = (T_cam_base[:3, :3] @ P.T).T + T_cam_base[:3, 3]
    uv, z = project_points(P_cam, K)
    H, W = mask.shape
    res = []
    for n, (u, v), zz in zip(names, uv, z):
        ui, vi = int(round(u)), int(round(v))
        inside_img = 0 <= ui < W and 0 <= vi < H
        on_mask = bool(mask[vi, ui]) if inside_img else False
        res.append({"joint": n, "u": float(u), "v": float(v), "z_cam": float(zz),
                    "in_image": inside_img, "on_person_mask": on_mask,
                    "pass": inside_img and on_mask})
    return res


# ------------------------------------------------------------------ 主流程

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--frame", type=Path, required=True, help="真机抓的 JPEG")
    ap.add_argument("--arm", choices=["left", "right"], default="left")
    ap.add_argument("--joints-deg", type=float, nargs=6, required=True,
                    help="该臂当前 J1..J6（度），从 /api/status 读")
    ap.add_argument("--pose", choices=["standing", "squat"], default="standing")
    ap.add_argument("--mode", choices=["camera", "floor"], default="camera",
                    help="camera=按像素+深度放置；floor=站在相机地面投影前方")
    ap.add_argument("--u", type=float, default=320.0, help="camera 模式的像素横坐标")
    ap.add_argument("--v", type=float, default=200.0, help="camera 模式的像素纵坐标")
    ap.add_argument("--auto-frame", action="store_true",
                    help="camera 模式：自动搜索让人全身入画的像素位置")
    ap.add_argument("--distance", type=float, default=1.20,
                    help="floor 模式：站在相机地面投影前方多少米")
    ap.add_argument("--arm-base-height", type=float, default=1.05,
                    help="臂基座离地高度（米，假设值）")
    ap.add_argument("--outdir", type=Path, default=HERE / "runs")
    ap.add_argument("--tag", default="ar")
    args = ap.parse_args()

    root = ROOT
    K, dist, T_base_link_cam, T_base_link_link6, he = load_camera_chain(
        args.arm, args.joints_deg, root)

    img = cv2.imread(str(args.frame))
    if img is None:
        raise SystemExit(f"读不到 {args.frame}")
    undist = cv2.undistort(img, K, dist, None, K)

    cfg = PlannerConfig()
    local = human_joints_local(args.pose)
    if args.mode == "camera":
        if args.auto_frame:
            # 自动取景：找一个让全身入画（留 margin）的像素位置
            best = None
            for v in range(40, 440, 5):
                for u in range(140, 500, 10):
                    try:
                        cand, _, _ = place_person_camera(
                            T_base_link_cam, K, local, u, v, args.arm_base_height)
                    except ValueError:
                        continue
                    pts = []
                    for name, val in cand.items():
                        pc = np.linalg.inv(T_base_link_cam)[:3, :3] @ np.asarray(val)                              + np.linalg.inv(T_base_link_cam)[:3, 3]
                        if pc[2] <= 1e-6:
                            pts = None
                            break
                        pts.append((K[0, 0] * pc[0] / pc[2] + K[0, 2],
                                    K[1, 1] * pc[1] / pc[2] + K[1, 2]))
                    if not pts:
                        continue
                    xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
                    m = 20.0
                    if min(xs) < m or max(xs) > 640 - m or min(ys) < m or max(ys) > 480 - m:
                        continue
                    # 取「能全身入画的最大的人」，但要求人体框靠近画面中心
                    # （推到边缘会让检测器认不出来）
                    cxn = (min(xs) + max(xs)) / 2.0
                    cyn = (min(ys) + max(ys)) / 2.0
                    if abs(cxn - 320) > 90 or abs(cyn - 240) > 110:
                        continue
                    score = -((max(xs) - min(xs)) + (max(ys) - min(ys)))
                    if best is None or score < best[0]:
                        best = (score, u, v)
            if best is None:
                return {"ok": False, "error": "no framing that fits the whole body"}
            args.u, args.v = best[1], best[2]
        joints_base, center, Rp = place_person_camera(
            T_base_link_cam, K, local, args.u, args.v, args.arm_base_height)
    else:
        joints_base, center, Rp = place_person_floor(
            T_base_link_cam, local, args.distance, args.arm_base_height)

    caps = capsules_from_joints(joints_base, cfg)
    T_cam_base = np.linalg.inv(T_base_link_cam)
    caps_cam = [((T_cam_base[:3, :3] @ a + T_cam_base[:3, 3]),
                 (T_cam_base[:3, :3] @ b + T_cam_base[:3, 3]), r) for a, b, r in caps]
    spheres, radii = capsule_spheres(caps_cam)

    mask, depth, color = render_person(undist.shape, K, spheres, radii)
    comp = undist.copy()
    comp[mask] = color[mask]

    vis = comp.copy()
    for n, j in joints_base.items():
        p_cam = T_cam_base[:3, :3] @ np.asarray(j) + T_cam_base[:3, 3]
        uv, _ = project_points(p_cam[None, :], K)
        u, v = float(uv[0, 0]), float(uv[0, 1])
        if 0 <= int(u) < vis.shape[1] and 0 <= int(v) < vis.shape[0]:
            cv2.circle(vis, (int(u), int(v)), 4, (0, 0, 255), 2)
            cv2.putText(vis, n, (int(u) + 6, int(v) - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 255), 1)

    # --- 独立验证：把本臂自己的夹爪指尖按同一几何链投影回画面 ---
    tips_base, tip_mid, tool_axis = gripper_fingertips_base(
        T_base_link_link6, cfg.finger_len_m)
    T_cam_base = np.linalg.inv(T_base_link_cam)
    tips_cam = (T_cam_base[:3, :3] @ tips_base.T).T + T_cam_base[:3, 3]
    tips_uv, tips_z = project_points(tips_cam, K)
    gval = cv2.imread(str(args.frame))
    gval = cv2.undistort(gval, K, dist, None, K)
    for i in range(tips_uv.shape[0]):
        u, v = float(tips_uv[i, 0]), float(tips_uv[i, 1])
        cv2.circle(gval, (int(round(u)), int(round(v))), 9, (0, 255, 255), 2)
        cv2.putText(gval, f"tip{i}", (int(round(u)) + 10, int(round(v))),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 2)
    imwrite_safe(args.outdir / f"{args.tag}_gripper_check.jpg", gval)
    gripper_check = {
        "fingertips_base": tips_base.tolist(),
        "fingertips_uv": tips_uv.tolist(),
        "fingertip_depth_m": tips_z.tolist(),
        "in_image": [bool(0 <= u < 640 and 0 <= v < 480) for u, v in tips_uv],
    }

    check = self_check(joints_base, mask, K, T_base_link_cam)
    gt_uv_list = [[c["u"], c["v"]] for c in check if c["in_image"]]
    npass = sum(int(c["pass"]) for c in check)

    args.outdir.mkdir(parents=True, exist_ok=True)
    imwrite_safe(args.outdir / f"{args.tag}_ar.jpg", comp)
    imwrite_safe(args.outdir / f"{args.tag}_ar_marked.jpg", vis)
    dvis = np.where(np.isfinite(depth),
                    np.clip(255 * (1.0 - (depth - depth[mask].min()) /
                                    max(1e-6, depth[mask].max() - depth[mask].min())), 0, 255),
                    0).astype(np.uint8)
    imwrite_safe(args.outdir / f"{args.tag}_depth.png", dvis, ".png")

    gt = {
        "frame": str(args.frame), "arm": args.arm,
        "joints_deg_input": list(args.joints_deg),
        "K": K.tolist(), "dist": dist.tolist(),
        "T_base_link_link6": T_base_link_link6.tolist(),
        "T_base_link_cam": T_base_link_cam.tolist(),
        "handeye_loo": {"left": "2.55mm/1.42deg", "right": "3.25mm/1.14deg"},
        "pose": args.pose, "mode": args.mode, "distance_m": args.distance,
        "uv": [args.u, args.v], "placement": "standing on the floor",
        "auto_frame": bool(args.auto_frame),
        "arm_base_height_m": args.arm_base_height,
        "human_center_base": center.tolist(),
        "person_R_base": Rp.tolist(),
        "joints_base": joints_base,
        "projected_uv": {c["joint"]: [c["u"], c["v"]] for c in check},
        "projected_depth_m": {c["joint"]: round(c["z_cam"], 4) for c in check},
        "gt_bbox_uv": (lambda pts: {
            "x0": round(min(p[0] for p in pts), 1), "y0": round(min(p[1] for p in pts), 1),
            "x1": round(max(p[0] for p in pts), 1), "y1": round(max(p[1] for p in pts), 1),
            "center": [round((min(p[0] for p in pts) + max(p[0] for p in pts)) / 2, 1),
                       round((min(p[1] for p in pts) + max(p[1] for p in pts)) / 2, 1)],
        })([v for v in gt_uv_list]) if gt_uv_list else None,
        "self_check_pass": f"{npass}/{len(check)}",
        "self_check": check,
        "gripper_self_check": gripper_check,
        "person_pixel_fraction": float(mask.mean()),
        "notes": [
            "深度背景不可用，虚拟人与真实场景之间无遮挡处理（实验室背景在虚拟人之后）",
            "腕部相机画面底部被夹爪手指遮挡，属真实相机的固有遮挡",
            "human 关节来自参数化模型，未经真实人体测量标定",
        ],
    }
    (args.outdir / f"{args.tag}_groundtruth.json").write_text(
        json.dumps(gt, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps({
        "out_ar": str(args.outdir / f"{args.tag}_ar.jpg"),
        "out_marked": str(args.outdir / f"{args.tag}_ar_marked.jpg"),
        "self_check": f"{npass}/{len(check)}",
        "person_pixel_fraction": gt["person_pixel_fraction"],
        "failures": [c["joint"] for c in check if not c["pass"]],
        "gripper_tips_uv": gripper_check["fingertips_uv"],
        "gripper_tips_in_image": gripper_check["in_image"],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
