#!/usr/bin/env python3
"""BRIO 快照服务：给 8765 的 /frame?cam=4 提供数据源。

agilex-remote-server 把 cam4 配置成代理 `http://127.0.0.1:8774/brio.jpg`
（/etc/agilex-remote.env 里的 AGILEX_BRIO_FRAME_URL）。那个服务挂掉之后
车头画面就 503。这里用一个常驻 ffmpeg 进程 + MJPEG 分包重新提供它。

只读：只开摄像头读帧，不碰底盘/机械臂。

用法
    python3 brio_snapshot.py --device /dev/video4 --port 8774
    curl -s http://127.0.0.1:8774/brio.jpg -o /tmp/brio.jpg
"""
import argparse
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SOI = bytes((0xFF, 0xD8))
EOI = bytes((0xFF, 0xD9))


class FrameSource:
    """一个常驻 ffmpeg 读设备，内存里只保留最新一帧。"""

    def __init__(self, device, width, height, fps):
        self.device = device
        self.width = width
        self.height = height
        self.fps = fps
        self.frame = None
        self.lock = threading.Lock()
        self.ts = 0.0
        self.count = 0
        self.last_error = None

    def _pump(self):
        while True:
            try:
                cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
                       "-f", "v4l2", "-input_format", "mjpeg",
                       "-video_size", "%dx%d" % (self.width, self.height),
                       "-framerate", str(self.fps), "-i", self.device,
                       "-f", "mjpeg", "-q:v", "6", "-r", str(self.fps), "-"]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0)
                buf = b""
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        s = buf.find(SOI)
                        if s < 0:
                            buf = buf[-2:]
                            break
                        e = buf.find(EOI, s + 2)
                        if e < 0:
                            buf = buf[s:]
                            break
                        frame = buf[s:e + 2]
                        buf = buf[e + 2:]
                        with self.lock:
                            self.frame = frame
                            self.ts = time.time()
                            self.count += 1
                proc.wait(timeout=2)
            except Exception as exc:
                self.last_error = repr(exc)
            time.sleep(1.0)

    def start(self):
        threading.Thread(target=self._pump, daemon=True).start()

    def get(self):
        with self.lock:
            return self.frame, self.ts, self.count


class Handler(BaseHTTPRequestHandler):
    src = None

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            frame, ts, count = self.src.get()
            body = json_bytes({"ok": True, "frames": count,
                               "age_s": round(time.time() - ts, 3) if ts else None,
                               "error": self.src.last_error})
            return self._send(200, "application/json", body)
        if path != "/brio.jpg":
            return self._send(404, "text/plain", "not found")
        frame, ts, count = self.src.get()
        if not frame:
            return self._send(503, "text/plain", "no frame yet")
        return self._send(200, "image/jpeg", frame)

    def _send(self, code, ctype, body):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def json_bytes(obj):
    import json
    return json.dumps(obj, ensure_ascii=False).encode()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--device", default="/dev/video4")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=int, default=8)
    ap.add_argument("--port", type=int, default=8774)
    args = ap.parse_args()
    src = FrameSource(args.device, args.width, args.height, args.fps)
    src.start()
    Handler.src = src
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("brio snapshot on 127.0.0.1:%d from %s" % (args.port, args.device), flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
