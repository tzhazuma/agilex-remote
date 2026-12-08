#!/usr/bin/env python3
"""GVHMR single-person video mocap backend (kimi-harness plugin, port 8792).

Endpoints::

    GET  /health
    POST /infer  {"kind":"mocap","schema_version":1,"task":"body_pose",
                  "payload":{"frames_b64":[...],"fps":15,"cam":12}}

Two modes of the same file:

  server    stdlib HTTP server (no torch).  Each request is handed to a
            one-shot subprocess running inside the GVHMR venv, so a crashed
            or OOM'd inference never takes the server down and the CUDA
            context is always released.
  --worker  runs inside envs/gvhmr (torch 2.8+cu128): frames -> temp mp4 ->
            official tools/demo/demo.py preprocess + HMR4D predict.

GVHMR only produces SMPL-X body parameters. Nothing here retargets to a
robot, so ``usable_for_motion`` is always false.
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MOCAP_ROOT = "/mnt/data/mocap5090"
REPO = os.path.join(MOCAP_ROOT, "repos/GVHMR")
SHIM = os.path.join(MOCAP_ROOT, "shim")  # local pytorch3d.transforms stand-in
PYTHON = os.path.join(MOCAP_ROOT, "envs/gvhmr/bin/python")
RUN_ROOT = os.path.join(MOCAP_ROOT, "runs/http")
CKPT_DIR = os.path.join(REPO, "inputs/checkpoints")

# GPU 3 is somebody else's training; stick to GPU 0.
GPU_INDEX = os.environ.get("MOCAP_GPU", "0")

HOST = os.environ.get("MOCAP_HOST", "0.0.0.0")
PORT = int(os.environ.get("MOCAP_PORT", "8792"))
FALLBACK_PORT = 8793

SCHEMA_VERSION = 1
KINDS = ("mocap",)
MODELS = {"mocap": "GVHMR"}
TASKS = ("body_pose",)

MAX_BODY_BYTES = 256 * 1024 * 1024
MAX_FRAMES = 900
WORKER_TIMEOUT_S = float(os.environ.get("MOCAP_TIMEOUT", "900"))
KEEP_RUNS = int(os.environ.get("MOCAP_KEEP_RUNS", "20"))

UNUSABLE_REASON = (
    "SMPL body parameters describe a human; no retargeting to Piper exists"
)

WEIGHT_FILES = (
    "gvhmr/gvhmr_siga24_release.ckpt",
    "hmr2/epoch=10-step=25000.ckpt",
    "vitpose/vitpose-h-multi-coco.pth",
    "yolo/yolov8x.pt",
    "body_models/smplx/SMPLX_NEUTRAL.npz",
)

HERE = os.path.dirname(os.path.abspath(__file__))
INFER_LOCK = threading.Lock()
STARTED = time.time()


def log(msg):
    sys.stderr.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    sys.stderr.flush()


def weights_found():
    return all(os.path.getsize(os.path.join(CKPT_DIR, f)) > 0 for f in WEIGHT_FILES
               if os.path.exists(os.path.join(CKPT_DIR, f))) and all(
        os.path.exists(os.path.join(CKPT_DIR, f)) for f in WEIGHT_FILES)


# --------------------------------------------------------------------------
# worker: runs inside the GVHMR venv, one request per process
# --------------------------------------------------------------------------
def worker_main():
    req_path = sys.argv[2]
    with open(req_path) as fh:
        req = json.load(fh)
    out_dir = req["out_dir"]
    fps = float(req.get("fps") or 30.0)
    static_cam = bool(req.get("static_cam"))
    frames = req["frames"]

    import cv2
    import numpy as np
    import torch

    sys.path.insert(0, REPO)
    sys.path.insert(0, SHIM)
    os.chdir(REPO)

    # torch>=2.6 flips torch.load to weights_only=True; ultralytics 8.2.42 and the
    # local checkpoints need the old behaviour.  All paths are local.
    _orig_load = torch.load

    def _load(*a, **kw):
        kw.setdefault("weights_only", False)
        return _orig_load(*a, **kw)

    torch.load = _load

    # demo.py imports the pytorch3d renderer at module scope but never calls it
    # on the inference path (its cp310/cu121 wheel cannot load on sm_120).
    import types
    fake = types.ModuleType("hmr4d.utils.vis.renderer")
    fake.Renderer = object
    fake.get_global_cameras_static = lambda *a, **k: None
    fake.get_ground_params_from_points = lambda *a, **k: None
    sys.modules["hmr4d.utils.vis.renderer"] = fake

    import importlib.util
    spec = importlib.util.spec_from_file_location("gvhmr_demo", os.path.join(REPO, "tools/demo/demo.py"))
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)

    from hmr4d.utils.net_utils import detach_to_cpu

    imgs = []
    for b64 in frames:
        raw = np.frombuffer(base64.b64decode(b64), np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError("a frame is not a decodable image")
        if imgs and img.shape != imgs[0].shape:
            img = cv2.resize(img, (imgs[0].shape[1], imgs[0].shape[0]))
        imgs.append(img)

    h, w = imgs[0].shape[:2]
    video_path = os.path.join(out_dir, "0_frames.mp4")
    writer = cv2.VideoWriter(video_path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    if not writer.isOpened():
        raise RuntimeError("cv2.VideoWriter could not open mp4v")
    for img in imgs:
        writer.write(img)
    writer.release()

    # demo.py hardcodes 30 fps on its internal re-encode, so write our mp4 at
    # the requested rate and let the frame count carry the timing information.
    sys.argv = ["demo.py", "--video", video_path, "--output_root", out_dir]
    if static_cam:
        sys.argv.append("-s")

    torch.cuda.reset_peak_memory_stats()
    cfg = demo.parse_args_to_cfg()
    demo.run_preprocess(cfg)
    data = demo.load_data_dict(cfg)

    model = demo.hydra.utils.instantiate(cfg.model, _recursive_=False)
    model.load_pretrained_model(cfg.ckpt_path)
    model = model.eval().cuda()
    pred = model.predict(data, static_cam=cfg.static_cam)
    pred = detach_to_cpu(pred)
    torch.save(pred, cfg.paths.hmr4d_results)

    bbx = torch.load(cfg.paths.bbx)["bbx_xyxy"].float()
    ok = torch.isfinite(bbx).all(dim=1) & ((bbx[:, 2] - bbx[:, 0]) > 1.0) & ((bbx[:, 3] - bbx[:, 1]) > 1.0)
    frames_detected = int(ok.sum())

    transl = pred["smpl_params_global"]["transl"]
    transl = (transl[0] if transl.dim() == 3 else transl).float().numpy()

    peak_gib = torch.cuda.max_memory_allocated() / 2 ** 30
    result = {
        "frames": int(len(imgs)),
        "persons": [{
            "frames_detected": frames_detected,
            "has_smpl": bool("body_pose" in pred["smpl_params_global"]),
            "root_traj_shape": [int(transl.shape[0]), 3],
            "joints_used": ["smplx"],
        }],
        "note": "single-person; no retargeting",
    }
    sys.stdout.write(json.dumps({
        "ok": True,
        "result": result,
        "debug": {
            "peak_gpu_allocated_GiB": round(float(peak_gib), 2),
            "static_cam": bool(cfg.static_cam),
            "fps": fps,
            "out_dir": out_dir,
        },
    }) + "\n")


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------
class RequestError(Exception):
    pass


def prune_runs():
    try:
        runs = sorted((os.path.join(RUN_ROOT, d) for d in os.listdir(RUN_ROOT)),
                      key=os.path.getmtime)
        for old in runs[:-KEEP_RUNS]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


def run_inference(payload, task):
    if not isinstance(payload, dict):
        raise RequestError("payload must be an object")
    frames = payload.get("frames_b64")
    if not isinstance(frames, list) or not frames:
        raise RequestError("payload.frames_b64 must be a non-empty list")
    if len(frames) > MAX_FRAMES:
        raise RequestError("too many frames (%d > %d)" % (len(frames), MAX_FRAMES))
    for i, f in enumerate(frames):
        if not isinstance(f, str) or not f:
            raise RequestError("frames_b64[%d] must be a non-empty string" % i)
        try:
            if not base64.b64decode(f, validate=True):
                raise ValueError
        except Exception:
            raise RequestError("frames_b64[%d] is not valid base64" % i)

    fps = payload.get("fps", 30)
    try:
        fps = float(fps)
    except (TypeError, ValueError):
        raise RequestError("payload.fps must be a number")
    if not (1.0 <= fps <= 240.0):
        raise RequestError("payload.fps out of range")

    cam = payload.get("cam")
    static_cam = cam is None or (isinstance(cam, int) and cam < 0)

    os.makedirs(RUN_ROOT, exist_ok=True)
    out_dir = os.path.join(RUN_ROOT, uuid.uuid4().hex[:12] + "_" + task)
    os.makedirs(out_dir, exist_ok=True)
    req_path = os.path.join(out_dir, "request.json")
    with open(req_path, "w") as fh:
        json.dump({"frames": frames, "fps": fps, "static_cam": static_cam,
                   "out_dir": out_dir}, fh)

    env = os.environ.copy()
    env["CUDA_VISIBLE_DEVICES"] = GPU_INDEX
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("PYTHONPATH", None)
    proc = subprocess.run([PYTHON, os.path.abspath(__file__), "--worker", req_path],
                          capture_output=True, timeout=WORKER_TIMEOUT_S, env=env)
    stdout = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    stderr = proc.stderr.decode("utf-8", "replace").strip().splitlines()
    if proc.returncode != 0 or not stdout:
        tail = stderr[-1] if stderr else "no stderr"
        raise RuntimeError("worker exited %d: %s" % (proc.returncode, tail))
    try:
        obj = json.loads(stdout[-1])
    except ValueError:
        raise RuntimeError("worker printed non-JSON: %s" % stdout[-1][:200])
    if not obj.get("ok"):
        raise RuntimeError(obj.get("error") or "worker failed")
    prune_runs()
    return obj


class Handler(BaseHTTPRequestHandler):
    server_version = "kimi-mocap/0.1.0"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.split("?")[0] != "/health":
            return self._json(404, {"ok": False, "error": "not found"})
        return self._json(200, {
            "ok": True,
            "mode": "plugin",
            "kinds": list(KINDS),
            "models": dict(MODELS),
            "weights_found": weights_found(),
        })

    def do_POST(self):
        if self.path.split("?")[0] != "/infer":
            return self._json(404, {"ok": False, "error": "not found"})
        t0 = time.time()
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > MAX_BODY_BYTES:
            return self._json(200, {"ok": False, "error": "missing or oversized body"})
        try:
            body = json.loads(self.rfile.read(n).decode())
        except Exception:
            return self._json(200, {"ok": False, "error": "invalid json body"})
        if not isinstance(body, dict):
            return self._json(200, {"ok": False, "error": "invalid json body"})
        try:
            if body.get("kind") not in KINDS:
                raise RequestError("unknown kind %r" % (body.get("kind"),))
            if body.get("schema_version") != SCHEMA_VERSION:
                raise RequestError("unsupported schema_version %r" % (body.get("schema_version"),))
            task = body.get("task")
            if task not in TASKS:
                raise RequestError("unsupported task %r" % (task,))
            if not weights_found():
                raise RuntimeError("GVHMR weights missing under %s" % CKPT_DIR)
            if not INFER_LOCK.acquire(timeout=WORKER_TIMEOUT_S):
                raise RuntimeError("another inference is still running")
            try:
                obj = run_inference(body.get("payload"), task)
            finally:
                INFER_LOCK.release()
        except RequestError as exc:
            return self._json(200, {"ok": False, "error": str(exc)})
        except subprocess.TimeoutExpired:
            return self._json(200, {"ok": False,
                                    "error": "inference timed out after %ds" % WORKER_TIMEOUT_S})
        except Exception as exc:
            log("infer failed: %s" % exc)
            return self._json(200, {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})

        log("infer ok %.1fs %s" % (time.time() - t0, obj.get("debug")))
        return self._json(200, {
            "ok": True,
            "kind": "mocap",
            "result": obj["result"],
            "latency_ms": int((time.time() - t0) * 1000),
            "usable_for_motion": False,
            "reason": UNUSABLE_REASON,
        })


def serve():
    srv = None
    for port in (PORT, FALLBACK_PORT, FALLBACK_PORT + 1):
        try:
            srv = ThreadingHTTPServer((HOST, port), Handler)
            if port != PORT:
                log("port %d busy, listening on %d instead" % (PORT, port))
            break
        except OSError as exc:
            log("bind %s:%d failed: %s" % (HOST, port, exc))
    if srv is None:
        sys.exit("no free port for mocap server")
    log("kimi-mocap backend on %s:%d (weights_found=%s)"
        % (srv.server_address[0], srv.server_address[1], weights_found()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", metavar="REQUEST_JSON")
    args = ap.parse_args()
    if args.worker:
        try:
            worker_main()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            sys.stdout.write(json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}) + "\n")
            sys.exit(1)
    else:
        serve()


if __name__ == "__main__":
    main()
