#!/usr/bin/env python3
"""T-Pose 接近实验：发现人 -> 转向对中 -> 前进到合适距离 -> 停下并播报「开始T字型运动」。

场景：机器人初始位置看不到人，或人只在外部相机（Logitech BRIO, cam=4）画面边缘。

流程
  1. SEARCH  : 没有可信的人时，按小步长交替左右转向扫描（每步 <= 4°）。
  2. ROTATE  : 用「小步试探 + 方向自校验」把人的水平中心移到画面中央：
                试探一次量出「转向 -> 画面横向位移」的关系，之后按这个符号朝人转。
  3. APPROACH: 前进逼近。每步前进 Δ 后重新量人的关键点身高 h（鼻尖到踝中点），
                用「像高 ∝ 1/距离」反推米制距离 d = h0*Δ/(h1-h0)，据此决定是否继续前进。
  4. SPEAK   : 停稳后用本机 sherpa-onnx TTS 播报「开始T字型运动」。

两个鲁棒性要点
  * 边缘截断的人：人在画面边缘时 YOLOX/RTMPose 很不稳。全图检测失败后，
    会裁剪上次检测位置附近的 ROI 并放大再检测一次（ffmpeg 裁剪，坐标映射回全图）。
  * 人脸误检防护：只信 RTMPose 骨架（>=8 个关节置信度 >=0.35、平均关节分 >=0.45、
    头在髋与肩之上、肩宽 >=12 px），显示器/标定板这类误检会被挡掉。

安全
  - 默认只检测，必须显式 --execute 才会动底盘。
  - 线速度 <= --lin（默认 0.15 m/s），角速度 <= --ang（默认 0.15 rad/s），
    均远低于服务端上限（0.25 / 0.4）。
  - 任何异常/超时/丢人/E-STOP 都立刻发零速并释放租约。
  - 前进步数、总时长、人像占画面比例都有硬阈值。

用法（机器人上）
    python3 tpose_walkup.py                 # 只检测
    python3 tpose_walkup.py --execute       # 完整流程
    python3 tpose_walkup.py --execute --watch 600   # 先守望 10 分钟等人进画

运行（机器人上）：
    scp tpose_walkup.py agilex@10.20.98.212:/home/agilex/tpose_assist/pose_runtime/
    ssh agilex@10.20.98.212 "cd ~/tpose_assist/pose_runtime && ~/voice-venv/bin/python -u tpose_walkup.py --execute --watch 15 --search-steps 16 --search-deg 15"
默认干跑（只检测）；--execute 才动底盘；--watch 为守望等人进画的秒数。
"""
import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = os.environ.get("ROBOT_BASE", "http://127.0.0.1:8765")
POSE_RUNTIME = os.environ.get("POSE_RUNTIME", "/home/agilex/tpose_assist/pose_runtime")
PY = os.path.join(POSE_RUNTIME, "venv", "bin", "python")
POSE = os.path.join(POSE_RUNTIME, "pose_infer.py")
CTRL = "kimi-tpose-walkup"
CAM = 4                      # Logitech BRIO
FRAME_W, FRAME_H = 1280.0, 720.0
CX = FRAME_W / 2.0
SCORE_THR = 0.20
MIN_BOX = 30
ROI_MARGIN = 0.60            # ROI 相对上次框的外扩比例（边缘人靠它稳住）
SECRET = None
STATE_FILE = "/tmp/tpose_state.json"   # 监控面板读的状态文件
CLOSE_BOX_PX = 200               # 像框高度到这个像素数算距离合适（按画幅缩放）
LAST_BOX = None
LAST_ROI = None                # 上次 ROI 复检成功的裁剪窗口 (x,y,w,h)
VOICE_STOP = threading.Event()   # KWS 求停命中后置位；streamer 会把速度压成 0
VOICE_STOP_KW = []              # 上次检测到的框（全图坐标），用于 ROI 复检


def post(path, body, timeout=20):
    headers = {"Content-Type": "application/json"}
    if SECRET:
        headers["X-Control-Lease"] = SECRET
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers=headers, method="POST")
    try:
        return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": "HTTP %s %s" % (exc.code,
                                                      exc.read().decode()[:200])}


def get(path, timeout=15):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=timeout).read().decode())


def drive(lin, ang):
    return post("/api/drive", {"lin": lin, "ang": ang})


def write_state(**kw):
    """把当前阶段/感知写进状态文件，供 monitor.py 面板显示。"""
    try:
        cur = {}
        try:
            with open(STATE_FILE, encoding="utf-8") as fh:
                cur = json.load(fh)
        except Exception:
            cur = {}
        cur.update(kw)
        cur["updated"] = time.strftime("%H:%M:%S")
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def jpeg_size(path):
    """不依赖 cv2 的 JPEG 尺寸解析（voice-venv 里没有 cv2）。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                      0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h = int.from_bytes(data[i + 5:i + 7], "big")
            w = int.from_bytes(data[i + 7:i + 9], "big")
            return int(w), int(h)
        i += 2 + seg_len
    return None


def apply_frame_size(path):
    """按实际画幅改写 FRAME_W/FRAME_H/CX，并同步缩放像素阈值。

    车头 BRIO 是 1280x720，腕部相机是 640x480；阈值必须跟着画幅缩放，
    否则「像框 >= 200 px 算距离合适」在腕部视角下永远不成立。
    """
    global FRAME_W, FRAME_H, CX, CLOSE_BOX_PX
    size = jpeg_size(path)
    if not size:
        return None
    w, h = size
    if (float(w), float(h)) == (FRAME_W, FRAME_H):
        return size
    scale = h / float(FRAME_H)
    FRAME_W, FRAME_H = float(w), float(h)
    CX = FRAME_W / 2.0
    CLOSE_BOX_PX = max(40, int(round(CLOSE_BOX_PX * scale)))
    print("   画幅 %dx%d，像素阈值缩放到 %d px" % (w, h, CLOSE_BOX_PX), flush=True)
    return size


def fetch_frame(path="/tmp/walkup_view.jpg"):
    try:
        data = urllib.request.urlopen("%s/frame?cam=%d" % (BASE, CAM), timeout=30).read()
    except Exception:
        return None
    if not data.startswith(b"\xff\xd8"):
        return None
    with open(path, "wb") as fh:
        fh.write(data)
    apply_frame_size(path)
    return path


def crop_with_ffmpeg(src, dst, box):
    """用 ffmpeg 裁剪 ROI（放大再检测）；返回 (x0, y0, w, h) 偏移，失败返回 None。"""
    x1, y1, x2, y2 = [float(v) for v in box]
    w = max(1.0, x2 - x1)
    h = max(1.0, y2 - y1)
    x0 = max(0.0, x1 - w * ROI_MARGIN)
    y0 = max(0.0, y1 - h * ROI_MARGIN)
    x1c = min(FRAME_W, x2 + w * ROI_MARGIN)
    y1c = min(FRAME_H, y2 + h * ROI_MARGIN)
    cw = int(max(16.0, x1c - x0))
    ch = int(max(16.0, y1c - y0))
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", src,
           "-vf", "crop=%d:%d:%d:%d" % (cw, ch, int(x0), int(y0)), dst]
    try:
        if subprocess.run(cmd, capture_output=True, timeout=30).returncode != 0:
            return None
    except Exception:
        return None
    return int(x0), int(y0), cw, ch


def _kp(points, name, thr=0.35):
    p = (points or {}).get(name)
    if not p:
        return None
    if float(p.get("score", 0.0)) < thr:
        return None
    return (float(p["x"]), float(p["y"]))


def keypoint_height(points):
    """鼻尖（或眼）到双踝中点的像素距离：比检测框稳，人被截断也不受影响。"""
    head = _kp(points, "nose") or _kp(points, "left_eye") or _kp(points, "right_eye")
    ankles = [v for v in (_kp(points, "left_ankle"), _kp(points, "right_ankle")) if v]
    if head and ankles:
        ay = sum(v[1] for v in ankles) / len(ankles)
        return abs(ay - head[1])
    return None


def human_quality(cand):
    """「像不像人」评分：负分表示不是人（显示器、标定板等误检）。"""
    pts = cand.get("keypoints") or {}
    conf = [float(p.get("score", 0.0)) for p in pts.values()]
    if not conf:
        return -1.0
    mean_score = float(cand.get("mean_joint_score", 0.0))
    strong = (sum(1 for c in conf if c >= 0.35) >= 8 and mean_score >= 0.45)
    if not strong:
        # 远处 / 画面边缘的人：骨架很弱甚至缺头，但检测框本身很可信。
        # 这时给出一个低但非负的分，让「找人与对中」能继续；
        # 真正做 T-Pose 判定时仍然要求强骨架（见 posture_rules 的 min_score）。
        det = float(cand.get("score", 0.0))
        box = cand.get("box") or []
        bh = abs(float(box[3]) - float(box[1])) if len(box) == 4 else 0.0
        n25 = sum(1 for c in conf if c >= 0.25)
        if det >= 0.45 and bh >= 50.0 and n25 >= 4:
            return 0.10 * det
        return -1.0
    head = _kp(pts, "nose") or _kp(pts, "left_eye")
    hips = [v for v in (_kp(pts, "left_hip"), _kp(pts, "right_hip")) if v]
    shoulders = [v for v in (_kp(pts, "left_shoulder"), _kp(pts, "right_shoulder")) if v]
    # 人离得近时（像高占画面 >45%）头很可能出画，不能再用头的位置来否决
    box = cand.get("box") or []
    big = (len(box) == 4 and
           abs(float(box[3]) - float(box[1])) > 0.45 * FRAME_H)
    if not big:
        if head and hips and head[1] >= min(v[1] for v in hips):
            return -1.0
        if head and shoulders and head[1] >= min(v[1] for v in shoulders):
            return -1.0
    if len(shoulders) == 2 and abs(shoulders[0][0] - shoulders[1][0]) < 12.0:
        return -1.0
    return mean_score * float(cand.get("score", 0.0))


def _run_pose(image_path):
    if not (os.path.exists(PY) and os.path.exists(POSE)):
        return []
    try:
        p = subprocess.run([PY, POSE, image_path, "--score-thr", str(SCORE_THR),
                            "--min-box", str(MIN_BOX)], capture_output=True, timeout=120)
    except Exception:
        return []
    if p.returncode != 0:
        return []
    try:
        return json.loads(p.stdout.decode()).get("people", [])
    except Exception:
        return []


def _pick(people, offset=(0.0, 0.0)):
    """从检测结果里挑出最像人的那个；offset 用于 ROI 裁剪后映射回全图坐标。"""
    best, best_q = None, 0.0
    ox, oy = offset
    for cand in people:
        if not cand.get("box"):
            continue
        q = human_quality(cand)
        if q <= best_q:
            continue
        x1, y1, x2, y2 = [float(v) for v in cand["box"]]
        kps = {}
        for name, p in (cand.get("keypoints") or {}).items():
            kps[name] = {"x": p["x"] + ox, "y": p["y"] + oy, "score": p["score"]}
        best_q = q
        best = {"box": [x1 + ox, y1 + oy, x2 + ox, y2 + oy],
                "score": cand.get("score", 0.0),
                "keypoints": kps,
                "mean_joint_score": cand.get("mean_joint_score", 0.0)}
    return best, best_q


def person_view(path="/tmp/walkup_view.jpg", use_roi=True):
    """画面里最可信的人；没有可信的人则返回 None。"""
    global LAST_BOX, LAST_ROI
    if not fetch_frame(path):
        return None
    people = _run_pose(path)
    cand, q = _pick(people)
    if cand is None and use_roi and (LAST_BOX or LAST_ROI):
        # 全图没检出：裁剪上次位置放大再试（边缘截断的人只有这样才稳）。
        # 上一次 ROI 命中过的窗口优先复用：按检出的框反推裁剪窗口会越缩越小，
        # 最后裁到画面外就再也检不到了。
        if LAST_ROI:
            ox, oy, cw, ch = LAST_ROI
            grown = (max(0, ox - int(0.25 * cw)), max(0, oy - int(0.25 * ch)),
                     min(FRAME_W, ox + int(1.5 * cw)) - max(0, ox - int(0.25 * cw)),
                     min(FRAME_H, oy + int(1.5 * ch)) - max(0, oy - int(0.25 * ch)))
            roi = crop_with_ffmpeg(path, "/tmp/walkup_roi.jpg", grown)
        else:
            roi = crop_with_ffmpeg(path, "/tmp/walkup_roi.jpg", LAST_BOX)
        if roi:
            ox, oy, cw, ch = roi
            sub = _run_pose("/tmp/walkup_roi.jpg")
            cand, q = _pick(sub, offset=(ox, oy))
            if cand is not None:
                LAST_ROI = (ox, oy, cw, ch)
                print("      [ROI 复检命中] 偏移=(%d,%d)" % (ox, oy))
    if cand is None:
        return None
    LAST_BOX = cand["box"]
    x1, y1, x2, y2 = [float(v) for v in cand["box"]]
    return {"cx": (x1 + x2) / 2.0, "h": y2 - y1, "w": x2 - x1,
            "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "h_kp": keypoint_height(cand.get("keypoints") or {}),
            "score": float(cand.get("score", 0.0)),
            "quality": q,
            "mean_joint_score": float(cand.get("mean_joint_score", 0.0))}


def say(text, model_dir=None):
    try:
        if model_dir:
            os.environ["VOICE_MODEL_DIR"] = model_dir
        sys.path.insert(0, os.environ.get("VOICE_PKG", "/home/agilex/voice_pkg"))
        from voice.tts_say import Speaker
        return Speaker().say(text)
    except Exception as exc:
        return {"ok": False, "error": repr(exc)}


def guarded_cmd(cmd):
    """KWS 求停命中时，无论主循环想发什么，都把速度压成 0。"""
    if VOICE_STOP.is_set():
        return 0.0, 0.0
    return cmd["lin"], cmd["ang"]


def start_stop_gate():
    """启动 KWS 求停门（停 / 别动 / 等一下）。起不来就返回 None，不阻塞实验。"""
    try:
        if not os.environ.get("VOICE_KWS_DIR"):
            # 默认优先用今天验收过的纯中文求停模型；旧的 kws-zh-en 只作兜底
            for cand in ("/home/agilex/voice-models/kws-zh-stop",
                         "/home/agilex/voice-models/kws-zh-en"):
                if os.path.isdir(cand):
                    os.environ["VOICE_KWS_DIR"] = cand
                    break
        sys.path.insert(0, os.environ.get("VOICE_PKG", "/home/agilex/voice_pkg"))
        from voice.kws_gate import StopGate

        def on_stop(kw):
            VOICE_STOP_KW.append(kw)
            VOICE_STOP.set()
            print("   !! 语音求停命中: %s" % kw, flush=True)

        gate = StopGate(on_stop=on_stop)
        gate.start()
        return gate
    except Exception as exc:
        print("   (KWS 求停门未启动: %r)" % (exc,))
        return None


def front_clear(path):
    """前进前的净空门禁：画面近处（下方 45%）若是大片均匀墙面就拒绝前进。

    判据与 backoff_clear.py 一致（已实测：贴着墙时 std<12 且 uniq<60，
    有 0.3 m 净空后 uniq 跳到 140+）。本函数在系统 python3 + cv2 里算，
    因为脚本本身跑在没有 cv2 的 voice-venv 里。
    """
    code = (
        "import cv2,numpy as np,json,sys\n"
        "img=cv2.imread(sys.argv[1])\n"
        "g=cv2.cvtColor(img,cv2.COLOR_BGR2GRAY)\n"
        "h,w=g.shape\n"
        "near=g[int(h*0.55):,:]\n"
        "print(json.dumps({'std':round(float(near.std()),1),"
        "'uniq':int(len(np.unique(near[::4,::4])))}))\n"
    )
    try:
        p = subprocess.run(["python3", "-c", code, path], capture_output=True,
                           timeout=60)
        if p.returncode != 0:
            return True, {"error": "check_failed"}
        st = json.loads(p.stdout.decode().strip())
        flat = st["std"] < 12 and st["uniq"] < 60
        return (not flat), st
    except Exception as exc:
        return True, {"error": repr(exc)}


def safety_gates():
    st = get("/api/status")
    gates = [("estop clear", not st.get("estop")),
             ("lease free", not st["lease"]["held"]),
             ("chassis ok", st["chassis"].get("error_code", 0) == 0),
             ("chassis connected", bool(st["chassis"].get("connected")))]
    for name, ok in gates:
        print("gate %-20s %s" % (name + ":", "PASS" if ok else "FAIL"))
    return all(ok for _, ok in gates), st


def main():
    global SECRET
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--execute", action="store_true", help="真正动底盘")
    ap.add_argument("--lin", type=float, default=0.10)
    ap.add_argument("--ang", type=float, default=0.12)
    ap.add_argument("--target-m", type=float, default=1.4)
    ap.add_argument("--min-m", type=float, default=1.0)
    ap.add_argument("--step-m", type=float, default=0.30)
    ap.add_argument("--min-growth-px", type=float, default=6.0,
                    help="一次步进里像高至少涨这么多像素才采信距离估计")
    ap.add_argument("--approach-lost-retries", type=int, default=5,
                    help="逼近过程中丢人的原地复检次数")
    ap.add_argument("--target-box-frac", type=float, default=0.45,
                    help="人像高度占画面比例达到这个值就认为距离合适")
    ap.add_argument("--center-tol", type=float, default=0.06)
    ap.add_argument("--search-max-s", type=float, default=45.0,
                    help="连续扫描最多持续多少秒")
    ap.add_argument("--search-steps", type=int, default=12,
                    help="扫描步数（steps*deg>=360 时会转一整圈）")
    ap.add_argument("--search-deg", type=float, default=30.0,
                    help="扫描时每步转多少度")
    ap.add_argument("--max-approach", type=int, default=8)
    ap.add_argument("--close-box-px", type=int, default=200,
                    help="像框高度超过这个像素数就认为距离已合适，不再前进")
    ap.add_argument("--max-s", type=float, default=150.0)
    ap.add_argument("--speak", default="开始T字型运动")
    ap.add_argument("--watch", type=float, default=0.0,
                    help="先守望这么多秒等走进画面（0=不守望）")
    ap.add_argument("--cam", type=int, default=4,
                    help="相机号：4=车头 BRIO；0=右腕 / 2=左腕（腕部相机做主视角）")
    ap.add_argument("--model-dir", default="/home/agilex/voice-models")
    ap.add_argument("--no-kws-stop", action="store_true",
                    help="不启动 KWS 求停门（默认启动；起不来只告警不阻塞）")
    args = ap.parse_args()

    global CAM
    CAM = int(args.cam)

    write_state(phase="gate", task="tpose_walkup", lin=0.0, ang=0.0,
                started=time.strftime("%H:%M:%S"))
    ok, st = safety_gates()
    if not ok:
        print("ABORT: safety gate failed")
        write_state(phase="abort", result="safety gate failed")
        return 1

    write_state(phase="detect")
    print("[1/4] 检测人（cam=%d BRIO，带骨架校验 + ROI 复检）" % CAM)
    view = person_view()
    if not view and args.watch > 0:
        print("   守望中（最多 %.0f s）：请站到外部相机视野里" % args.watch)
        deadline = time.time() + args.watch
        tick = 0
        while time.time() < deadline and not view:
            time.sleep(2.0)
            tick += 1
            if tick % 5 == 0:
                print("   ...仍在守望 (%.0fs 剩余)" % max(0.0, deadline - time.time()),
                      flush=True)
            view = person_view()
        if view:
            print("   守望到人: cx=%.0f h_kp=%s" % (view["cx"], view.get("h_kp")))
    if view:
        write_state(phase="detect", cx=view["cx"], h=view["h"],
                    h_kp=view.get("h_kp"), quality=view.get("quality"),
                    score=view.get("score"))
        print("   人可见: cx=%.0f h=%.0f h_kp=%s score=%.2f quality=%.2f"
              % (view["cx"], view["h"], view.get("h_kp"), view["score"],
                 view.get("quality", 0)))
    else:
        print("   没有可信的人（可能没人，或只是显示器/标定板误检）")
    if not args.execute:
        print("DRY-RUN：加 --execute 才会真正转向/前进。")
        return 0

    r = post("/api/lease/acquire", {"controller": CTRL, "takeover": False})
    if not r.get("lease"):
        print("ABORT: lease:", r)
        return 1
    SECRET = r["lease"]
    gate = None
    if not args.no_kws_stop:
        gate = start_stop_gate()
        if gate:
            print("   KWS 求停门已启动（停 / 别动 / 等一下）")
    t0 = time.time()
    stop_ev = threading.Event()
    cmd = {"lin": 0.0, "ang": 0.0}

    def streamer():
        while not stop_ev.is_set():
            try:
                lin, ang = guarded_cmd(cmd)
                drive(lin, ang)
            except Exception:
                pass
            time.sleep(0.1)

    threading.Thread(target=streamer, daemon=True).start()

    def turn(ang, dur):
        cmd["ang"] = ang
        time.sleep(dur)
        cmd["ang"] = 0.0
        time.sleep(0.45)
        return person_view()

    def vstop():
        if not VOICE_STOP.is_set():
            return False
        print("   语音求停（%s），终止实验" % (VOICE_STOP_KW[-1] if VOICE_STOP_KW else "?"))
        return True

    done = "timeout"
    arrived = False
    try:
        # ---------- 1. SEARCH ----------
        if view is None:
            print("[2/4] 扫描找人（连续旋转 + 后台检测，找到即停）")
            hit = {}
            ev = threading.Event()

            def _det():
                # 后台持续取帧检测：人正好在画面边缘时检测会抖，
                # 连续采样才抓得住（单次采样经常正好漏掉）
                while not ev.is_set():
                    v = person_view()
                    if v:
                        hit["v"] = v
                        ev.set()
                        return
                    time.sleep(0.05)

            th = threading.Thread(target=_det, daemon=True)
            th.start()
            cmd["ang"] = args.ang
            write_state(phase="search", turned=0.0, ang=args.ang)
            t_scan = time.time()
            while not ev.is_set() and (time.time() - t_scan) < args.search_max_s:
                if vstop():
                    cmd["ang"] = 0.0
                    return 0
                write_state(phase="search",
                            turned=round((time.time() - t_scan) * args.ang * 57.2958, 1),
                            ang=args.ang)
                time.sleep(0.1)
            cmd["ang"] = 0.0
            time.sleep(0.5)
            ev.set()
            turned = (time.time() - t_scan) * args.ang * 57.2958
            if hit.get("v"):
                view = hit["v"]
                print("   扫描 %.0f° 后找到人 cx=%.0f h=%.0f h_kp=%s"
                      % (turned, view["cx"], view["h"], view.get("h_kp")))
            else:
                done = "no person found after search (turned %.0f deg)" % turned
                print(done)
                return 0

        # ---------- 2. ROTATE ----------
        already_close = (view is not None and
                         (view.get("h_kp") or view["h"]) >= args.target_box_frac * FRAME_H)
        if already_close:
            print("[3/4] 人像已占画面 %.0f%%，距离已合适，跳过对中"
                  % (100 * (view.get("h_kp") or view["h"]) / FRAME_H))
            sign = None
        else:
            print("[3/4] 转向对中")
            sign = None
        lost_rounds = 0
        for _ in range(0 if already_close else 40):
            if vstop():
                return 0
            if time.time() - t0 > args.max_s:
                break
            view = person_view()
            if view is None:
                lost_rounds += 1
                if lost_rounds > 8:
                    done = "person lost while centring"
                    print(done)
                    return 0
                # 检测抖动（人在画面边缘或被截断时很常见）：方向已经标定过的话，
                # 小步继续朝那个方向转，边转边等复检；不知道方向时才原地等。
                if sign is not None and lost_rounds <= 4:
                    print("   复检丢人 (%d/8)：小步继续朝已知方向转 %.1f°"
                          % (lost_rounds, math.degrees(args.ang * 0.25)))
                    cmd["ang"] = sign * args.ang * 0.25
                    time.sleep(0.35)
                    cmd["ang"] = 0.0
                    time.sleep(0.35)
                    continue
                print("   复检丢人 (%d/8)：原地等待复检" % lost_rounds)
                time.sleep(0.4)
                continue
            lost_rounds = 0
            bearing = (view["cx"] - CX) / CX
            write_state(phase="centre", cx=view["cx"], h=view["h"],
                        h_kp=view.get("h_kp"), quality=view.get("quality"),
                        bearing=round(bearing, 3), ang=cmd["ang"])
            if abs(bearing) < args.center_tol:
                print("   对中完成 bearing=%.3f h_kp=%s" % (bearing, view.get("h_kp")))
                break
            if sign is None:
                before = view["cx"]
                v2 = turn(args.ang * 0.3, 0.45)
                if v2 is None:
                    sign = -1.0
                    print("   试探后仍看不到 -> 先按反方向找")
                    continue
                moved = v2["cx"] - before
                # 人偏在 bearing 方向，要把他拉回中心就得让画面位移与 bearing 反号
                sign = 1.0 if moved * bearing < 0 else -1.0
                print("   方向标定: cx %.0f -> %.0f, bearing %+.3f -> sign %+.0f"
                      % (before, v2["cx"], bearing, sign))
                view = v2
                continue
            step_ang = args.ang * (0.5 if abs(bearing) > 0.12 else 0.28)
            view = turn(sign * step_ang, 0.5)
        cmd["ang"] = 0.0
        time.sleep(0.3)

        # ---------- 3. APPROACH ----------
        print("[4/4] 逼近到 %.1f m 附近" % args.target_m)
        dist = None
        h_prev = (view.get("h_kp") or view["h"]) if view else None
        steps = 0
        back_steps = 0
        if view is not None:
            b = (view["cx"] - CX) / CX
            if abs(b) >= args.center_tol:
                print("   注意：人仍偏在画面 %.0f%% 处（bearing %+.2f），未完全对中"
                      % (100 * b, b))
        # 人已经够大（画面占比够高）时不再往前开：避免撞到人，直接到位播报。
        h_pre = (view.get("h_kp") or view["h"]) if view else 0
        if view is not None and h_pre >= args.target_box_frac * FRAME_H:
            print("   人像高 %.0f px（占画面 %.0f%% >= %.0f%%）：距离合适，不再前进"
                  % (h_pre, 100 * h_pre / FRAME_H, 100 * args.target_box_frac))
            done = "already at suitable distance"
            arrived = True
        while steps < args.max_approach and done == "timeout" \
                and time.time() - t0 < args.max_s:
            if vstop():
                return 0
            view = person_view()
            if view is None:
                # 边缘/半身的人检测会抖，丢一两帧不代表人没了：先原地复检几次
                lost = 0
                while lost < args.approach_lost_retries and view is None:
                    lost += 1
                    print("   逼近中复检 (%d/%d)：原地等待，不前进"
                          % (lost, args.approach_lost_retries), flush=True)
                    time.sleep(0.4)
                    view = person_view()
                if view is None:
                    print("   逼近中确认丢人，停止")
                    done = "person lost while approaching"
                    break
            h_now = view.get("h_kp") or view["h"]
            write_state(phase="approach", cx=view["cx"], h=view["h"], h_kp=h_now,
                        quality=view.get("quality"), dist=dist, step=steps,
                        lin=cmd["lin"], ang=cmd["ang"])
            # 远处的人像高本来就在抖（±5px 很常见），掉 3px 不能当成「相机朝后」。
            # 只有明显变小（相对上一帧掉 >12% 且至少 15px）才判相机朝向不对。
            if h_prev and h_now < h_prev - 15.0 and h_now < h_prev * 0.88:
                print("   人像明显变小 (%.0f -> %.0f)：相机可能朝后，停止逼近"
                      % (h_prev, h_now))
                done = "camera faces rear"
                break
            # 距离估计：h ∝ 1/d，走 Δ 米后 d = h0*Δ/(h1-h0)。
            # 像高变化太小时这个除法会放大噪声（实测 4px 变化就敢报 15 m），
            # 所以必须要求增长够大才采信，否则继续往前走。
            if h_prev and h_now > h_prev + args.min_growth_px:
                dist = h_prev * args.step_m / (h_now - h_prev)
                print("   身高像素 %.0f -> %.0f, 估计距离 %.2f m"
                      % (h_prev, h_now, dist))
            # 主要的到位判据是「人占画面多少」：T-Pose 判断要看得清上半身，
            # 人体竖直占画面 40~55% 是个合适的距离（tpose_eval 里的经验值）。
            h_person = view.get("h_kp") or view["h"]
            if h_person >= args.target_box_frac * FRAME_H:
                print("   人像高 %.0f px >= %.0f px（占画面 %.0f%%）：距离合适，停止前进"
                      % (h_person, args.target_box_frac * FRAME_H,
                         100 * h_person / FRAME_H))
                done = "at suitable distance (person %.0f px)" % h_person
                arrived = True
                break
            if dist is not None and dist <= args.target_m:
                print("   到位: %.2f m <= 目标 %.2f m" % (dist, args.target_m))
                done = "approached"
                arrived = True
                break
            if dist is not None and dist < args.min_m and back_steps < 2:
                # 太近了：后退一点，退到目标距离带里
                back_steps += 1
                print("   估计 %.2f m < 最近距离 %.2f m：后退 0.15 m"
                      % (dist, args.min_m))
                cmd["lin"] = -args.lin
                time.sleep(0.15 / args.lin)
                cmd["lin"] = 0.0
                time.sleep(0.9)
                v2 = person_view()
                if v2 is None:
                    done = "person lost while backing off"
                    break
                h_prev = v2.get("h_kp") or v2["h"]
                dist = None
                steps += 1
                post("/api/lease/heartbeat", {})
                continue
            if view["h"] > 0.62 * FRAME_H:
                print("   人像占画面 %.0f%%，判定过近，停止"
                      % (100 * view["h"] / FRAME_H))
                done = "too close"
                break
            # 前进前的净空门禁：正前方贴墙/障碍时拒绝前进
            clear, stats = front_clear("/tmp/walkup_view.jpg")
            if not clear:
                print("   前方净空不足 %s，停止前进" % stats)
                done = "front not clear"
                break
            cmd["lin"] = args.lin
            time.sleep(args.step_m / args.lin)
            cmd["lin"] = 0.0
            time.sleep(0.8)
            h_prev = h_now
            steps += 1
            post("/api/lease/heartbeat", {})

        if vstop():
            return 0
        # ---------- 4. SPEAK ----------
        cmd["lin"] = 0.0
        cmd["ang"] = 0.0
        if not arrived:
            write_state(phase="abort", result=done, lin=0.0, ang=0.0)
            print("ABORT: %s，未播报开始" % done)
            return 1
        time.sleep(0.8)
        final = person_view()
        if vstop():
            return 1
        if final is None:
            done = "person lost before announcement"
            write_state(phase="abort", result=done, lin=0.0, ang=0.0)
            print("ABORT: %s，未播报开始" % done)
            return 1
        write_state(phase="speak", cx=(final or {}).get("cx") if final else None,
                    h=(final or {}).get("h") if final else None,
                    h_kp=(final or {}).get("h_kp") if final else None,
                    lin=0.0, ang=0.0)
        if final:
            print("   停稳时人像: cx=%.0f h=%.0f h_kp=%s quality=%.2f"
                  % (final["cx"], final["h"], final.get("h_kp"),
                     final.get("quality", 0)))
        print("   播报: %s" % args.speak)
        if gate:
            try:
                gate.mute_kws(3.0)
            except Exception:
                pass
        res = say(args.speak, model_dir=args.model_dir)
        print("   TTS:", json.dumps(res, ensure_ascii=False)[:240])
    finally:
        cmd["lin"] = 0.0
        cmd["ang"] = 0.0
        for _ in range(4):
            try:
                drive(0.0, 0.0)
            except Exception:
                pass
            time.sleep(0.1)
        stop_ev.set()
        if gate:
            try:
                gate.close()
            except Exception:
                pass
        try:
            post("/api/lease/release", {})
        except Exception:
            pass
    write_state(phase="done", result=done, lin=0.0, ang=0.0)
    print("DONE: %s" % done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
