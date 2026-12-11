#!/usr/bin/env python3
"""机器人 HTTP 客户端：给 coach_loop / follow_dog 用的最小实现。

只依赖 8765 端口的远程控制服务：
    GET  /frame?cam=N        取 JPEG 帧
    GET  /api/status         底盘 / 手臂状态
    POST /api/lease/acquire  申请控制租约
    POST /api/lease/heartbeat
    POST /api/lease/release
    POST /api/drive          {"lin":..,"ang":..}
    POST /api/arm            {"arm":..,"joint":..,"delta_deg":..}

所有速度都在这里被夹紧（max_lin / max_ang），即使上层算错了也发不出去超限速度。
"""
import json
import os
import time
import urllib.error
import urllib.request


class RobotError(RuntimeError):
    pass


class RobotClient:
    def __init__(self, base="http://127.0.0.1:8765", controller="kimi-follow",
                 max_lin=0.10, max_ang=0.12, timeout=10):
        self.base = base.rstrip("/")
        self.controller = controller
        self.max_lin = float(max_lin)
        self.max_ang = float(max_ang)
        self.timeout = float(timeout)
        self.lease = None
        self._last_hb = 0.0
        self.hb_interval_s = 5.0      # 租约 TTL 只有 20 s，必须自己续

    # ------------------------------------------------------------ transport
    def _url(self, path):
        return self.base + path

    def _post(self, path, body, with_lease=True, timeout=None):
        headers = {"Content-Type": "application/json"}
        if with_lease and self.lease:
            headers["X-Control-Lease"] = self.lease
        req = urllib.request.Request(self._url(path), data=json.dumps(body).encode(),
                                     headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode()[:300]
            raise RobotError("%s -> HTTP %s %s" % (path, exc.code, body))
        except Exception as exc:
            raise RobotError("%s -> %r" % (path, exc))

    def _get(self, path, timeout=None):
        try:
            with urllib.request.urlopen(self._url(path), timeout=timeout or self.timeout) as r:
                return r.read()
        except Exception as exc:
            raise RobotError("%s -> %r" % (path, exc))

    # ---------------------------------------------------------------- lease
    def acquire(self):
        out = self._post("/api/lease/acquire",
                          {"controller": self.controller, "takeover": False})
        if not out.get("lease"):
            raise RobotError("lease refused: %s" % out)
        self.lease = out["lease"]
        return self.lease

    def heartbeat(self, force=False):
        if not self.lease:
            return None
        now = time.time()
        if not force and now - self._last_hb < self.hb_interval_s:
            return None
        self._last_hb = now
        try:
            return self._post("/api/lease/heartbeat", {})
        except RobotError:
            return None

    def release(self):
        if not self.lease:
            return None
        try:
            return self._post("/api/lease/release", {})
        finally:
            self.lease = None

    # -------------------------------------------------------------- sensing
    def status(self):
        return json.loads(self._get("/api/status").decode())

    def grab_frame(self, cam, path):
        data = self._get("/frame?cam=%d" % int(cam), timeout=20)
        if not data.startswith(b"\xff\xd8"):
            raise RobotError("cam %d did not return a jpeg" % cam)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    # -------------------------------------------------------------- motion
    def drive(self, lin, ang):
        """发速度指令；超过上限一律夹紧。"""
        lin = max(-self.max_lin, min(self.max_lin, float(lin)))
        ang = max(-self.max_ang, min(self.max_ang, float(ang)))
        self.heartbeat()          # 续租约：租约 TTL 只有 20 s
        return self._post("/api/drive", {"lin": lin, "ang": ang}, timeout=3)

    def stop(self):
        return self.drive(0.0, 0.0)

    def move_arm(self, side, joint, delta_deg):
        return self._post("/api/arm", {"arm": side, "joint": joint,
                                       "delta_deg": float(delta_deg)})


class PoseBackend:
    """调用机器人上的 2D 姿态后端（pose_runtime/venv 里的 pose_infer.py）。"""

    def __init__(self, runtime="/home/agilex/tpose_assist/pose_runtime",
                 score_thr=0.20, min_box=30):
        self.runtime = runtime
        self.py = os.path.join(runtime, "venv", "bin", "python")
        self.script = os.path.join(runtime, "pose_infer.py")
        self.score_thr = float(score_thr)
        self.min_box = int(min_box)

    def available(self):
        return os.path.exists(self.py) and os.path.exists(self.script)

    def infer(self, image_path):
        import subprocess
        p = subprocess.run([self.py, self.script, image_path,
                            "--score-thr", str(self.score_thr),
                            "--min-box", str(self.min_box)],
                           capture_output=True, timeout=120)
        if p.returncode != 0:
            raise RobotError("pose backend exited %d: %s"
                             % (p.returncode, p.stderr.decode()[-200:]))
        return json.loads(p.stdout.decode())
