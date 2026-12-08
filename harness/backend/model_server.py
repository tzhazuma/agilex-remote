#!/usr/bin/env python3
"""Standalone VLM backend for kimi-harness (stdlib only).

Endpoints on 127.0.0.1:8791 by default (override with VLM_HOST/VLM_PORT)::

    POST /infer   {"image_b64": "...", "task": "...", "schema_version": 1}
    GET  /health

Two modes:

  stub    no model is loaded; a fixed, schema-valid answer per task is
          returned and every answer carries ``"simulated": true``.
  plugin  VLM_PYTHON + VLM_MODEL are set: ``backend/runner.py`` is invoked
          in a subprocess (torch/transformers live in that interpreter).
          If the runner fails (missing deps, timeout, bad JSON) the server
          keeps serving and degrades to the stub, still flagged simulated.

This file must never import torch/transformers itself.
"""
import base64
import copy
import json
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("VLM_HOST", "127.0.0.1")
PORT = int(os.environ.get("VLM_PORT", "8791"))

SCHEMA_VERSION = 1
TASKS = ("board_visible", "person_present", "scene_summary")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
PLUGIN_TIMEOUT_S = float(os.environ.get("VLM_TIMEOUT", "60"))

HERE = os.path.dirname(os.path.abspath(__file__))
RUNNER = os.path.join(HERE, "runner.py")

RESULT_KEYS = {
    "board_visible": {"present", "bbox", "bearing", "confidence"},
    "person_present": {"present", "bbox", "bearing", "confidence"},
    "scene_summary": {"summary", "bbox", "bearing", "confidence"},
}
METRIC_RE = re.compile(r"\d+\s*(?:mm|cm|毫米|厘米|米)", re.IGNORECASE)

# bbox is normalized pixels only.  For "absent" answers the whole frame is
# reported, because the model has no localized region to point at.
STUB_RESULTS = {
    "board_visible": {"present": True, "bbox": [0.30, 0.30, 0.52, 0.62],
                      "bearing": "center", "confidence": 0.82},
    "person_present": {"present": False, "bbox": [0.0, 0.0, 1.0, 1.0],
                       "bearing": "center", "confidence": 0.31},
    "scene_summary": {"summary": "工作台上有一块深色板件，画面右侧是桌面边缘",
                      "bbox": [0.30, 0.30, 0.52, 0.62],
                      "bearing": "center", "confidence": 0.60},
}

LAST_PLUGIN_ERROR = None


class RequestError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.message = message
        self.code = code


def plugin_config():
    python = os.environ.get("VLM_PYTHON")
    model = os.environ.get("VLM_MODEL")
    if python and model:
        return {"python": python, "model": model}
    return None


def stub_result(task):
    obj = copy.deepcopy(STUB_RESULTS[task])
    obj["simulated"] = True
    return obj


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def result_ok(task, obj):
    """Same contract the robot-side validator enforces."""
    if not isinstance(obj, dict):
        return False
    if set(obj) != RESULT_KEYS[task]:
        return False
    bbox = obj.get("bbox")
    if not isinstance(bbox, list) or len(bbox) != 4 or not all(_is_num(v) for v in bbox):
        return False
    x1, y1, x2, y2 = [float(v) for v in bbox]
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        return False
    cx = (x1 + x2) / 2.0
    expected = "left" if cx < 0.4 else ("right" if cx > 0.6 else "center")
    if obj.get("bearing") != expected:
        return False
    conf = obj.get("confidence")
    if not _is_num(conf) or not (0.0 <= float(conf) <= 1.0):
        return False
    if task in ("board_visible", "person_present") and not isinstance(obj.get("present"), bool):
        return False
    if task == "scene_summary" and not (isinstance(obj.get("summary"), str) and obj["summary"].strip()):
        return False
    return not METRIC_RE.search(json.dumps(obj, ensure_ascii=False))


def run_plugin(cfg, task, image_b64):
    proc = subprocess.run(
        [cfg["python"], RUNNER, "--model", cfg["model"], "--task", task],
        input=image_b64.encode("ascii"), capture_output=True,
        timeout=PLUGIN_TIMEOUT_S)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("runner exited %d: %s" % (proc.returncode, err[-1] if err else "no stderr"))
    obj = json.loads(proc.stdout.decode("utf-8", "replace"))
    if not result_ok(task, obj):
        raise RuntimeError("runner output violates the result schema")
    return obj


def infer(body):
    global LAST_PLUGIN_ERROR
    task = body.get("task")
    if task not in TASKS:
        raise RequestError("unknown task %r" % (task,))
    version = body.get("schema_version")
    if version != SCHEMA_VERSION:
        raise RequestError("unsupported schema_version %r" % (version,))
    image_b64 = body.get("image_b64")
    if not isinstance(image_b64, str) or not image_b64:
        raise RequestError("image_b64 must be a non-empty base64 string")
    try:
        image = base64.b64decode(image_b64, validate=True)
    except Exception:
        raise RequestError("image_b64 is not valid base64")
    if not image:
        raise RequestError("image_b64 decodes to zero bytes")
    if len(image) > MAX_IMAGE_BYTES:
        raise RequestError("image too large (%d bytes)" % len(image), code=413)

    cfg = plugin_config()
    if cfg:
        try:
            obj = run_plugin(cfg, task, image_b64)
            LAST_PLUGIN_ERROR = None
            return obj, "plugin"
        except Exception as exc:
            LAST_PLUGIN_ERROR = "%s: %s" % (type(exc).__name__, exc)
            sys.stderr.write("plugin failed, degrading to stub: %s\n" % LAST_PLUGIN_ERROR)
    return stub_result(task), "stub"


class Handler(BaseHTTPRequestHandler):
    server_version = "kimi-vlm/0.1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n <= 0 or n > (MAX_IMAGE_BYTES * 2):
            return None
        try:
            return json.loads(self.rfile.read(n).decode())
        except Exception:
            return None

    def do_GET(self):
        if self.path.split("?")[0] != "/health":
            return self._json(404, {"ok": False, "error": "not found"})
        cfg = plugin_config()
        mode = "plugin" if cfg and not LAST_PLUGIN_ERROR else "stub"
        return self._json(200, {
            "ok": True,
            "mode": mode,
            "simulated": mode == "stub",
            "model": (cfg or {}).get("model", "stub"),
            "tasks": list(TASKS),
            "schema_version": SCHEMA_VERSION,
            "plugin_configured": bool(cfg),
            "last_plugin_error": LAST_PLUGIN_ERROR,
            "uptime_s": round(time.time() - STARTED, 1),
        })

    def do_POST(self):
        if self.path.split("?")[0] != "/infer":
            return self._json(404, {"ok": False, "error": "not found"})
        body = self._body()
        if not isinstance(body, dict):
            return self._json(400, {"ok": False, "error": "invalid json body"})
        try:
            obj, _mode = infer(body)
        except RequestError as exc:
            return self._json(exc.code, {"ok": False, "error": exc.message})
        return self._json(200, obj)


STARTED = time.time()


def build_server(host=HOST, port=PORT):
    return ThreadingHTTPServer((host, port), Handler)


def main():
    srv = build_server()
    cfg = plugin_config()
    print("kimi-vlm backend on %s:%d (mode=%s)%s"
          % (srv.server_address[0], srv.server_address[1],
             "plugin" if cfg else "stub",
             "" if cfg else "; all results are simulated"), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
