#!/usr/bin/env python3
"""机器人实时监控面板：相机视角 + 当前步骤 + 任务 + 模型 + 规划结果。

给调试用：一个页面里同时看到
  * 三个相机（腕部 0 / 腕部 2 / 车头 BRIO 4）的实时画面
  * 当前实验处于哪一步（搜索 / 对中 / 逼近 / 播报）
  * 最近一次感知（人的 cx / 像高 / 质量）与底盘速度
  * 用到的模型（感知后端、5090 上的 VLM、三个云端 LLM）以及最近一次规划结果

只读：不发任何运动指令，只读相机、状态文件、日志。

用法
    python3 monitor.py --port 8920 --host 0.0.0.0
    浏览器打开 http://<机器人IP>:8920/
"""
import argparse
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROBOT_BASE = os.environ.get("ROBOT_BASE", "http://127.0.0.1:8765")
STATE_FILE = os.environ.get("TPOSE_STATE", "/tmp/tpose_state.json")
PLANNER_FILE = os.environ.get("PLANNER_STATE", "/tmp/planner_last.json")
LOG_FILE = os.environ.get("WALKUP_LOG", "/tmp/walkup_run.log")
MODELS_JSON = os.environ.get("MODELS_JSON",
                             "/home/agilex/tpose_assist/kimi_harness/models.json")
PROVIDERS_JSON = os.environ.get("PLANNER_PROVIDERS",
                                "/home/agilex/.kimi-code/planner_providers.json")

HTML = """<!doctype html><html><head><meta charset="utf-8">
<title>AgileX 实验监控</title>
<style>
 body{font-family:system-ui,"Microsoft YaHei",sans-serif;background:#12151a;color:#e8e8e8;margin:0;padding:14px}
 h1{font-size:18px;margin:0 0 10px} h2{font-size:14px;margin:0 0 6px;color:#9fb3c8}
 .row{display:flex;gap:12px;flex-wrap:wrap}
 .card{background:#1b2028;border:1px solid #2a313c;border-radius:8px;padding:10px;flex:1;min-width:320px}
 img{width:100%;border-radius:6px;background:#000}
 table{border-collapse:collapse;width:100%;font-size:13px}
 td,th{border-bottom:1px solid #2a313c;padding:4px 6px;text-align:left}
 .k{color:#8fa3b8;width:140px}
 pre{background:#0d1014;border:1px solid #2a313c;border-radius:6px;padding:8px;
     font-size:12px;max-height:230px;overflow:auto;white-space:pre-wrap}
 .tag{display:inline-block;background:#243447;border-radius:4px;padding:1px 6px;margin:2px;font-size:12px}
</style></head><body>
<h1>AgileX 实时监控 <span id="ts" class="tag"></span></h1>
<div class="row">
  <div class="card"><h2>车头 BRIO (cam 4)</h2><img src="/img?cam=4&t=1"></div>
  <div class="card"><h2>右腕 (cam 0)</h2><img src="/img?cam=0&t=1"></div>
  <div class="card"><h2>左腕 (cam 2)</h2><img src="/img?cam=2&t=1"></div>
</div>
<div class="row" style="margin-top:12px">
  <div class="card"><h2>当前步骤 / 感知</h2><table id="state"></table></div>
  <div class="card"><h2>使用的模型</h2><table id="models"></table>
    <h2 style="margin-top:10px">最近一次规划（LLM thinking）</h2>
    <pre id="plan">—</pre></div>
</div>
<div class="card" style="margin-top:12px"><h2>运行日志（最近 40 行）</h2><pre id="log">—</pre></div>
<script>
function esc(s){return (s==null?"":String(s)).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]))}
async function tick(){
  try{
    const st=await (await fetch("/api/state?t="+Date.now())).json();
    document.getElementById("ts").textContent=new Date().toLocaleTimeString();
    const s=st.state||{};
    const rows=[["阶段 phase",s.phase],["步骤 step",s.step],["任务 task",s.task],
      ["人 cx / 像高",(s.cx!=null?s.cx+" px / "+(s.h!=null?s.h+" px":"?"):"—")],
      ["关键点高 h_kp",s.h_kp],["检测质量",s.quality],["底盘 lin/ang",(s.lin!=null?s.lin+" / "+s.ang:"—")],
      ["距离估计",s.dist],["已用时",s.elapsed_s],["更新时间",s.updated]];
    document.getElementById("state").innerHTML=rows.map(r=>"<tr><td class='k'>"+esc(r[0])+"</td><td>"+esc(r[1])+"</td></tr>").join("");
    document.getElementById("models").innerHTML=(st.models||[]).map(m=>"<tr><td class='k'>"+esc(m[0])+"</td><td>"+esc(m[1])+"</td></tr>").join("");
    document.getElementById("plan").textContent=st.plan?JSON.stringify(st.plan,null,1):"—";
    document.getElementById("log").textContent=st.log||"—";
  }catch(e){}
  document.querySelectorAll("img").forEach(i=>i.src=i.src.split("&t=")[0]+"&t="+Date.now());
  setTimeout(tick,1000);
}
tick();
</script></body></html>"""


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def tail(path, n=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-n:])
    except Exception:
        return ""


def models_table():
    rows = []
    reg = read_json(MODELS_JSON, {}) or {}
    for name, spec in (reg.get("backends") or {}).items():
        rows.append([name, "%s @ %s" % (spec.get("model", "?"), spec.get("url", "?"))])
    rows.append(["感知后端", "YOLOX-s + RTMPose-m (本机 CPU, pose_infer.py)"])
    prov = read_json(PROVIDERS_JSON, {}) or {}
    for name, spec in (prov.get("providers") or {}).items():
        rows.append(["规划 LLM " + name, "%s @ %s" % (spec.get("model", "?"),
                                                      spec.get("base_url", "?"))])
    return rows


class FrameCache(threading.Thread):
    """后台轮流抓三路相机并缓存。

    面板每秒刷新三张图，如果每次都去问相机服务器，会把它的采集泵打满
    （实测 /frame 会 503，而且实验脚本自己取帧也会被饿死）。所以这里
    单线程轮询、每 0.8 s 只抓一路，/img 直接返回缓存。
    """

    def __init__(self, cams=(4, 0, 2), period=0.8):
        super().__init__(daemon=True, name="frame-cache")
        self.cams = list(cams)
        self.period = period
        self.frames = {}
        self.lock = threading.Lock()
        self.count = 0
        self.last_error = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def run(self):
        i = 0
        while True:
            cam = self.cams[i % len(self.cams)]
            i += 1
            try:
                req = urllib.request.Request("%s/frame?cam=%s" % (ROBOT_BASE, cam))
                with self.opener.open(req, timeout=6) as resp:
                    data = resp.read()
                if data[:2] == bytes((0xff, 0xd8)):
                    with self.lock:
                        self.frames[cam] = data
                        self.count += 1
            except Exception as exc:
                self.last_error = repr(exc)
            time.sleep(self.period)

    def get(self, cam):
        with self.lock:
            return self.frames.get(cam)


CACHE = FrameCache()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, ctype, body):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            return self._send(200, "text/html; charset=utf-8", HTML)
        if path == "/api/state":
            payload = {
                "state": read_json(STATE_FILE, {}) or {},
                "plan": read_json(PLANNER_FILE, None),
                "models": models_table(),
                "log": tail(LOG_FILE, 40),
                "server_time": time.time(),
                "cache": {"cams": CACHE.cams, "frames": len(CACHE.frames),
                          "alive": CACHE.is_alive(),
                          "count": CACHE.count, "error": CACHE.last_error},
            }
            return self._send(200, "application/json; charset=utf-8",
                              json.dumps(payload, ensure_ascii=False))
        if path == "/img":
            cam = 4
            query = self.path.split("?", 1)[1] if "?" in self.path else ""
            for part in query.split("&"):
                if part.startswith("cam="):
                    try:
                        cam = int(part[4:])      # 缓存键是整数，不是字符串
                    except ValueError:
                        pass
            data = CACHE.get(cam)
            if data:
                return self._send(200, "image/jpeg", data)
            return self._send(503, "text/plain", "no cached frame for cam %s" % cam)
        return self._send(404, "text/plain", "not found")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8920)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()
    CACHE.start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("monitor on http://%s:%d" % (args.host, args.port), flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
