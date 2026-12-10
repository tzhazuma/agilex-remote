#!/usr/bin/env python3
"""VLM 后端适配层：把 OpenAI 兼容的视觉模型包装成 harness 要求的 /infer 契约。

harness 的契约（见 harness/skills_vlm.py 顶部注释）：
    request   {"image_b64": "...", "task": "...", "schema_version": 1}
    response  键集合必须严格等于任务 schema（唯一允许的额外键是 "simulated"）

任务 schema：
    board_visible   present(bool) bbox([x1,y1,x2,y2] 归一化) bearing(left|center|right) confidence(0..1)
    person_present  同上
    scene_summary   summary(str) bbox bearing confidence

硬约束（harness 会校验，不满足直接判失败）：
  * bbox 必须是 0<=x1<x2<=1、0<=y1<y2<=1 的归一化坐标；
  * bearing 必须由 bbox 中心推出：cx<0.4 -> left，cx>0.6 -> right，否则 center；
  * confidence 是 0..1 的数；
  * 回答里不能出现公制单位（mm/cm/米），所以摘要文本会被清洗；
  * 只能出现 schema 里的键。

用法（5090 上）：
    python3 vlm_adapter.py --port 8901 --vlm http://127.0.0.1:8000/v1 \
        --model Qwen/Qwen3-VL-4B-Instruct
然后在机器人 harness 的 models.json 里加一条：
    "vlm-5090-qwen3vl": {"url": "http://10.19.138.149:8901", "kind": "vlm",
                          "model": "Qwen/Qwen3-VL-4B-Instruct"}
"""
import argparse
import base64
import json
import re
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCHEMA_VERSION = 1
TASKS = {
    "board_visible": ("present", "bbox", "bearing", "confidence"),
    "person_present": ("present", "bbox", "bearing", "confidence"),
    "scene_summary": ("summary", "bbox", "bearing", "confidence"),
}

PROMPTS = {
    "person_present": (
        "Look at this robot camera image. Is there a person visible?\n"
        "Reply with ONLY a JSON object, no prose:\n"
        '{"present": true|false, "bbox": [x1, y1, x2, y2], "confidence": 0.0-1.0}\n'
        "Rules: bbox is normalized to the image (0..1, x from left, y from top) and must "
        " tightly enclose the person. If no person is visible, use present=false and "
        " bbox=[0,0,1,1]. confidence is your certainty about present and bbox."),
    "board_visible": (
        "Look at this robot camera image. Is a printed calibration board visible "
        "(a white board printed with a grid of black-and-white square markers)?\n"
        "Reply with ONLY a JSON object, no prose:\n"
        '{"present": true|false, "bbox": [x1, y1, x2, y2], "confidence": 0.0-1.0}\n'
        "Rules: bbox is normalized to the image (0..1) and must tightly enclose the "
        " board. If not visible, use present=false and bbox=[0,0,1,1]."),
    "scene_summary": (
        "Look at this robot camera image and describe the scene in ONE short sentence "
        "written in Simplified Chinese (简体中文), "
        "(what is in front of the robot, where the person is relative to the image "
        "centre). Do NOT use any distance units.\n"
        "Reply with ONLY a JSON object, no prose:\n"
        '{"summary": "...", "bbox": [x1, y1, x2, y2], "confidence": 0.0-1.0}\n'
        "Rules: bbox is normalized (0..1) and encloses the most relevant object "
        "(the person if there is one, else the main object). If nothing relevant, "
        " use bbox=[0,0,1,1]."),
}

METRIC_RE = re.compile(r"\d+\s*(?:mm|cm|毫米|厘米|米)", re.IGNORECASE)
JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def clamp_bbox(bbox):
    """把任意输入夹成合法的归一化框。"""
    try:
        vals = [float(v) for v in bbox][:4]
    except Exception:
        return [0.0, 0.0, 1.0, 1.0]
    if len(vals) != 4:
        return [0.0, 0.0, 1.0, 1.0]
    x1, y1, x2, y2 = vals
    x1, x2 = sorted((min(1.0, max(0.0, x1)), min(1.0, max(0.0, x2))))
    y1, y2 = sorted((min(1.0, max(0.0, y1)), min(1.0, max(0.0, y2))))
    if x2 - x1 < 1e-3:                     # 太窄就撑开一点，保证 x1 < x2
        cx = (x1 + x2) / 2.0
        x1, x2 = max(0.0, cx - 0.005), min(1.0, cx + 0.005)
    if y2 - y1 < 1e-3:
        cy = (y1 + y2) / 2.0
        y1, y2 = max(0.0, cy - 0.005), min(1.0, cy + 0.005)
    return [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)]


def bearing_for(cx):
    if cx < 0.4:
        return "left"
    if cx > 0.6:
        return "right"
    return "center"


def parse_model_reply(text, task):
    """从模型回复里抽出 JSON，并整理成 harness 能接受的形状。"""
    obj = {}
    m = JSON_BLOCK.search(text or "")
    if m:
        try:
            obj = json.loads(m.group(0))
        except Exception:
            obj = {}
    keys = TASKS[task]
    bbox = clamp_bbox(obj.get("bbox") or [0.0, 0.0, 1.0, 1.0])
    cx = (bbox[0] + bbox[2]) / 2.0
    out = {
        "bbox": bbox,
        "bearing": bearing_for(cx),
        "confidence": 0.0,
    }
    if "present" in keys:
        present = obj.get("present")
        if isinstance(present, str):
            present = present.strip().lower() in ("true", "yes", "1", "是")
        out["present"] = bool(present)
    if "summary" in keys:
        summary = str(obj.get("summary") or "").strip()
        summary = METRIC_RE.sub("", summary).strip()
        out["summary"] = summary or "no description"
    try:
        conf = float(obj.get("confidence", 0.0))
    except Exception:
        conf = 0.0
    out["confidence"] = round(min(1.0, max(0.0, conf)), 4)
    # 键集合必须严格等于 schema
    return {k: out[k] for k in keys}


def call_vlm(vlm_url, model, prompt, image_b64, timeout):
    body = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": 256,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + image_b64}},
            ],
        }],
    }
    req = urllib.request.Request(
        vlm_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    data = json.loads(raw)
    try:
        return data["choices"][0]["message"]["content"]
    except Exception:
        return ""


class Handler(BaseHTTPRequestHandler):
    vlm_url = "http://127.0.0.1:8000/v1"
    model = "Qwen/Qwen3-VL-4B-Instruct"
    timeout = 60.0

    def _json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.split("?")[0] == "/health":
            self._json(200, {"ok": True, "model": self.model,
                             "vlm_url": self.vlm_url, "tasks": list(TASKS)})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if self.path.split("?")[0] != "/infer":
            self._json(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            self._json(400, {"ok": False, "error": "bad request: %r" % exc})
            return
        task = payload.get("task")
        if task not in TASKS:
            self._json(400, {"ok": False, "error": "unknown task %r" % task})
            return
        image_b64 = payload.get("image_b64") or ""
        if not image_b64:
            self._json(400, {"ok": False, "error": "image_b64 required"})
            return
        t0 = time.time()
        try:
            reply = call_vlm(self.vlm_url, self.model, PROMPTS[task],
                             image_b64, self.timeout)
        except urllib.error.HTTPError as exc:
            self._json(502, {"ok": False, "error": "vlm http %s" % exc.code})
            return
        except Exception as exc:
            self._json(502, {"ok": False, "error": "vlm unreachable: %r" % exc})
            return
        result = parse_model_reply(reply, task)
        self._json(200, result)

    def log_message(self, fmt, *args):
        print("[vlm_adapter] " + (fmt % args), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8901)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--vlm", default="http://127.0.0.1:8000/v1",
                    help="OpenAI 兼容端点（含 /v1）")
    ap.add_argument("--model", default="Qwen/Qwen3-VL-4B-Instruct")
    ap.add_argument("--timeout", type=float, default=60.0)
    args = ap.parse_args()
    Handler.vlm_url = args.vlm
    Handler.model = args.model
    Handler.timeout = args.timeout
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("vlm_adapter on %s:%d -> %s (%s)"
          % (args.host, args.port, args.vlm, args.model), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
