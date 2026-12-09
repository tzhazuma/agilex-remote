#!/usr/bin/env python3
"""T-Pose 判定：双臂是否平齐（并给出该怎么说）。

只用 2D 关键点（COCO17），不需要深度。输出：
    ok            是否满足 T-Pose（双臂平齐 + 伸直 + 对称）
    residuals     各项残差（像素/角度）
    hints         可直接播报的中文短句（供 voice/ 播报）
    observable    关键点是否可信（被遮挡/出画时降级）

几何依据（PepperPose + 研究报告）：
  * 平齐：两肩的图像高度差要小（相对肩宽归一）
  * 伸直：肘角接近 180°
  * 对称：两臂相对躯干中轴的偏角对称
  * 人体竖直占画面 50–80% 是正常距离（过远/过近都不利于判定）
"""
import math

KEYS = ("left_shoulder", "right_shoulder", "left_elbow", "right_elbow",
        "left_wrist", "right_wrist", "left_hip", "right_hip", "nose",
        "left_ankle", "right_ankle")


def _pt(kps, name, min_score=0.3):
    v = kps.get(name) or {}
    if float(v.get("score", 0.0)) < min_score:
        return None
    return float(v["x"]), float(v["y"])


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _angle(a, b, c):
    """Angle at b in degrees."""
    v1 = (a[0] - b[0], a[1] - b[1])
    v2 = (c[0] - b[0], c[1] - b[1])
    n1 = math.hypot(*v1)
    n2 = math.hypot(*v2)
    if n1 < 1e-6 or n2 < 1e-6:
        return None
    cosv = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)))
    return math.degrees(math.acos(cosv))


def _mid(p, q):
    return ((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)


def evaluate(kps, image_h=480, image_w=640):
    """Evaluate a T-Pose attempt. Returns a dict (never raises)."""
    P = {k: _pt(kps, k) for k in KEYS}
    missing = [k for k, v in P.items() if v is None]
    out = {"ok": False, "residuals": {}, "hints": [], "observable": True,
           "missing": missing}
    ls, rs = P["left_shoulder"], P["right_shoulder"]
    le, re = P["left_elbow"], P["right_elbow"]
    lw, rw = P["left_wrist"], P["right_wrist"]
    lh, rh = P["left_hip"], P["right_hip"]
    if not all((ls, rs, le, re, lw, rw)):
        out["observable"] = False
        out["hints"] = ["我只看到一部分你的手臂，请转一下身让我看全"]
        # which joint is missing -> the coach must say it cannot judge that one
        order = (("left_shoulder", "左肩"), ("right_shoulder", "右肩"),
                 ("left_elbow", "左肘"), ("right_elbow", "右肘"),
                 ("left_wrist", "左手腕"), ("right_wrist", "右手腕"))
        first = next(((n, cn) for n, cn in order if P[n] is None), None)
        if first:
            out["focus_joint"] = first[0]
            out["focus_visible"] = False
            out["blind_joints"] = [n for n, _ in order if P[n] is None]
        return out

    shoulder_w = _dist(ls, rs)
    if shoulder_w < 20:
        out["observable"] = False
        out["hints"] = ["离我近一点，我看不清你的肩膀"]
        return out

    # 1) 肩高差（平齐度）：相对肩宽归一
    dy = abs(ls[1] - rs[1])
    out["residuals"]["shoulder_dy_px"] = round(dy, 1)
    out["residuals"]["shoulder_dy_ratio"] = round(dy / shoulder_w, 3)

    # 2) 肘角（伸直度）：接近 180
    for side, (sh, el, wr) in (("left", (ls, le, lw)), ("right", (rs, re, rw))):
        a = _angle(sh, el, wr)
        out["residuals"]["%s_elbow_deg" % side] = None if a is None else round(a, 1)

    # 3) 双臂相对躯干的仰角：应接近水平（0°）
    mid_hip = _mid(lh, rh) if (lh and rh) else _mid(ls, rs)
    for side, (sh, el, wr) in (("left", (ls, le, lw)), ("right", (rs, re, rw))):
        dx = wr[0] - sh[0]
        dy = wr[1] - sh[1]
        ang = math.degrees(math.atan2(-dy, abs(dx)))   # + = 高于肩
        out["residuals"]["%s_arm_pitch_deg" % side] = round(ang, 1)

    # 4) 对称性：两臂长度差
    len_l = _dist(ls, le) + _dist(le, lw)
    len_r = _dist(rs, re) + _dist(re, rw)
    out["residuals"]["arm_len_diff_ratio"] = round(
        abs(len_l - len_r) / max(1e-6, (len_l + len_r) / 2.0), 3)

    # 5) 人在画面中的占比（距离合理性）
    if P["nose"] and (P["left_ankle"] or P["right_ankle"]):
        ankle = P["left_ankle"] or P["right_ankle"]
        frac = abs(ankle[1] - P["nose"][1]) / float(image_h)
        out["residuals"]["body_height_frac"] = round(frac, 3)

    # ---- 判定 ----
    hints = []
    # 被遮挡/出画的关节先要说明：我们判不了它
    blind = []
    for name, cn in (("left_shoulder", "左肩"), ("right_shoulder", "右肩"),
                     ("left_elbow", "左肘"), ("right_elbow", "右肘")):
        if float((kps.get(name) or {}).get("score", 0)) < 0.3:
            blind.append((name, cn))
    for name, cn in blind[:1]:
        hints.insert(0, "我看不清你的%s，换个位置" % cn)
    ratio = out["residuals"]["shoulder_dy_ratio"]
    if ratio > 0.12:
        lower = "左" if ls[1] > rs[1] else "右"
        hints.append("%s肩再抬高一点" % lower)
    for side in ("left", "right"):
        e = out["residuals"].get("%s_elbow_deg" % side)
        if e is not None and e < 160:
            hints.append("%s臂要伸直" % ("左" if side == "left" else "右"))
        p = out["residuals"].get("%s_arm_pitch_deg" % side)
        if p is not None and abs(p) > 18:
            hints.append("%s臂放平一点" % ("左" if side == "left" else "右"))
    if out["residuals"]["arm_len_diff_ratio"] > 0.18:
        hints.append("两条手臂伸出的长度尽量一样")
    out["hints"] = hints
    out["ok"] = not hints
    # which joint the coach is talking about, and can we actually see it
    focus = None
    if blind:
        focus = blind[0][0]
    for h in hints:
        side = "left" if h.startswith("左") else ("right" if h.startswith("右") else None)
        part = "shoulder" if "肩" in h else ("elbow" if "臂" in h else None)
        if side and part:
            focus = "%s_%s" % (side, part)
            break
    out["focus_joint"] = focus
    out["focus_visible"] = (focus is not None
                            and float((kps.get(focus) or {}).get("score", 0)) >= 0.3)
    out["blind_joints"] = [n for n, _ in blind]
    return out
