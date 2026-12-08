#!/usr/bin/env python3
"""统一下游模型网关：pi0.5 (vla) + FastWAM (world)，监听 0.0.0.0:8792。

设计要点
--------
* 只用标准库 http.server，不依赖任何第三方包。
* 两个模型跑在各自 venv 的子进程里（worker_*.py），通过 stdin/stdout 逐行 JSON
  通信。换模型 = 杀掉当前 worker 子进程，CUDA 上下文随之销毁，显存必然归还，
  不存在框架级缓存泄漏的问题。
* 单模型常驻：同一时刻只有一类模型占着 GPU。
* 任何异常都返回 {"ok": false, "error": ...} 且 HTTP 200，进程不退出。
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HUB_DIR = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
HOST = "0.0.0.0"
PORT = 8792
GPU_INDEX = "0"  # GPU 3 有别人的任务，绝不使用

LOAD_TIMEOUT_S = 180.0  # 单次模型加载上限
INFER_TIMEOUT_S = 240.0  # 单次推理上限

MODELS = {"vla": "pi05_base", "world": "fastwam-libero"}

VLA_REASON = (
    "no Piper normalisation statistics installed: the pi05_base checkpoint ships no "
    "norm_stats, so actions are unnormalised model outputs; also no Piper-specific "
    "DeltaActions/EEDelta transform and no Piper camera/state contract, so the 32-dim "
    "vector has no calibrated meaning on the robot"
)
WORLD_REASON = (
    "LIBERO 7-dim end-effector deltas in LIBERO simulation units, not Piper joint "
    "commands; no Piper checkpoint/task statistics and the joint calibration and "
    "gripper mapping are missing"
)

WORKER_SPECS = {
    "vla": {
        "python": os.path.join(HOME, "agilex-experiments/pi05/openpi/.venv/bin/python"),
        "script": os.path.join(HUB_DIR, "worker_pi05.py"),
        "cwd": os.path.join(HOME, "agilex-experiments/pi05"),
        "env": {"JAX_PLATFORMS": "cuda", "XLA_PYTHON_CLIENT_PREALLOCATE": "false"},
    },
    "world": {
        "python": os.path.join(HOME, "agilex-experiments/fastwam/.venv/bin/python"),
        "script": os.path.join(HUB_DIR, "worker_fastwam.py"),
        "cwd": os.path.join(HOME, "agilex-experiments/fastwam/FastWAM"),
        "env": {
            "DIFFSYNTH_MODEL_BASE_PATH": os.path.join(
                HOME, "agilex-experiments/fastwam/checkpoints"
            ),
            "DIFFSYNTH_DOWNLOAD_SOURCE": "huggingface",
            "HF_ENDPOINT": "https://hf-mirror.com",
            "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
        },
    },
}


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def gpu_usage() -> list:
    try:
        out = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,memory.used",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        rows = []
        for line in out.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2:
                rows.append({"index": int(parts[0]), "used_mib": int(float(parts[1]))})
        return rows
    except Exception as exc:  # noqa: BLE001
        log(f"gpu_usage failed: {exc}")
        return []


class LoadTimeout(RuntimeError):
    pass


class Worker:
    """一个模型 = 一个子进程 + 逐行 JSON 协议。"""

    def __init__(self, kind: str):
        self.kind = kind
        self.spec = WORKER_SPECS[kind]
        self.proc = None
        self.q = queue.Queue()
        self.next_id = 0
        self.load_s = None
        self.errlog = os.path.join(HUB_DIR, f"{kind}_worker.log")

    def start(self) -> float:
        env = os.environ.copy()
        env.update(self.spec["env"])
        env["CUDA_VISIBLE_DEVICES"] = GPU_INDEX
        env["PYTHONUNBUFFERED"] = "1"
        log(f"[{self.kind}] spawning {self.spec['python']} {self.spec['script']}")
        err = open(self.errlog, "ab", buffering=0)
        self.proc = subprocess.Popen(
            [self.spec["python"], "-u", self.spec["script"]],
            cwd=self.spec["cwd"],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
            bufsize=1,
        )
        threading.Thread(target=self._pump, daemon=True).start()
        t0 = time.perf_counter()
        try:
            event = self.q.get(timeout=LOAD_TIMEOUT_S)
        except queue.Empty:
            self.stop()
            raise LoadTimeout(
                f"{self.kind} load exceeded {LOAD_TIMEOUT_S:.0f}s; "
                f"see {self.errlog}"
            )
        if event.get("event") != "ready":
            self.stop()
            raise RuntimeError(f"{self.kind} worker failed: {event}")
        self.load_s = time.perf_counter() - t0
        log(f"[{self.kind}] ready in {self.load_s:.2f}s ({event.get('detail', '')})")
        return self.load_s

    def _pump(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self.q.put(json.loads(line))
                except json.JSONDecodeError:
                    log(f"[{self.kind}] non-JSON stdout: {line[:300]}")
        except Exception as exc:  # noqa: BLE001
            log(f"[{self.kind}] stdout pump died: {exc}")
        finally:
            self.q.put({"event": "eof"})

    def request(self, payload: dict, timeout: float = INFER_TIMEOUT_S) -> dict:
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError(f"{self.kind} worker is not running")
        self.next_id += 1
        rid = self.next_id
        msg = dict(payload)
        msg["id"] = rid
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        deadline = time.perf_counter() + timeout
        while True:
            remain = deadline - time.perf_counter()
            if remain <= 0:
                raise TimeoutError(f"{self.kind} inference exceeded {timeout:.0f}s")
            event = self.q.get(timeout=remain)
            if event.get("event") == "eof":
                raise RuntimeError(f"{self.kind} worker exited; see {self.errlog}")
            if event.get("id") != rid:
                log(f"[{self.kind}] dropped out-of-order message: {event!r}"[:400])
                continue
            return event

    def stop(self) -> float:
        if self.proc is None:
            return 0.0
        t0 = time.perf_counter()
        proc, self.proc = self.proc, None
        try:
            if proc.poll() is None:
                proc.stdin.close()
                proc.terminate()
                try:
                    proc.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    log(f"[{self.kind}] terminate timed out, killing")
                    proc.kill()
                    proc.wait(timeout=15)
        except Exception as exc:  # noqa: BLE001
            log(f"[{self.kind}] stop error: {exc}")
        elapsed = time.perf_counter() - t0
        log(f"[{self.kind}] stopped in {elapsed:.2f}s")
        return elapsed


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.resident = None
        self.worker = None
        self.last_load_s = None
        self.last_unload_s = None

    def wait_gpu_release(self, budget: float = 25.0) -> float:
        """等 GPU0 显存真正回落到 ~2 MiB；进程退出后驱动回收有几秒滞后。"""
        t0 = time.perf_counter()
        used = None
        while time.perf_counter() - t0 < budget:
            rows = gpu_usage()
            used = next((r["used_mib"] for r in rows if r["index"] == 0), None)
            if used is not None and used < 500:
                break
            time.sleep(0.5)
        waited = time.perf_counter() - t0
        log(f"[hub] gpu0 released after {waited:.2f}s (used_mib={used})")
        return waited

    def ensure(self, kind: str) -> dict:
        """把 GPU 切到目标模型，返回本次的换入换出耗时。"""
        info = {"swapped": False, "load_s": 0.0, "unload_s": 0.0}
        if self.resident == kind and self.worker is not None:
            return info
        info["swapped"] = True
        if self.worker is not None:
            info["unload_s"] = self.worker.stop() + self.wait_gpu_release()
            self.worker = None
            self.resident = None
            self.last_unload_s = info["unload_s"]
            log(f"[hub] after unload gpus={gpu_usage()}")
        self.worker = Worker(kind)
        info["load_s"] = self.worker.start()
        self.last_load_s = info["load_s"]
        self.resident = kind
        log(f"[hub] after load gpus={gpu_usage()}")
        return info

    def shutdown(self) -> None:
        with self.lock:
            if self.worker is not None:
                self.worker.stop()
                self.wait_gpu_release()
                self.worker = None
                self.resident = None
            log(f"[hub] shutdown gpus={gpu_usage()}")


HUB = Hub()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "model-hub/1.0"

    def log_message(self, fmt, *args):  # noqa: N802
        log(f"[http] {self.address_string()} {fmt % args}")

    def _send(self, obj: dict, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        try:
            if self.path.split("?")[0] == "/health":
                self._send(
                    {
                        "ok": True,
                        "mode": "plugin",
                        "kinds": ["vla", "world"],
                        "resident": HUB.resident,
                        "models": MODELS,
                        "gpus": gpu_usage(),
                        "timings": {
                            "load_s": HUB.last_load_s,
                            "unload_s": HUB.last_unload_s,
                        },
                    }
                )
            else:
                self._send({"ok": False, "error": f"unknown path {self.path}"})
        except Exception as exc:  # noqa: BLE001
            log(f"[health] error: {exc}")
            try:
                self._send({"ok": False, "error": str(exc)})
            except Exception:  # noqa: BLE001
                pass

    def do_POST(self):  # noqa: N802
        try:
            if self.path.split("?")[0] != "/infer":
                self._send({"ok": False, "error": f"unknown path {self.path}"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            req = json.loads(raw.decode("utf-8") or "{}")
            self._send(handle_infer(req))
        except Exception as exc:  # noqa: BLE001
            log(f"[infer] unhandled: {exc!r}")
            try:
                self._send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            except Exception:  # noqa: BLE001
                pass


def handle_infer(req: dict) -> dict:
    t0 = time.perf_counter()
    kind = req.get("kind")
    if kind not in MODELS:
        return {"ok": False, "error": f"kind must be one of {list(MODELS)}, got {kind!r}"}
    sv = req.get("schema_version", 1)
    if sv != 1:
        return {"ok": False, "error": f"unsupported schema_version {sv!r} (expect 1)"}
    payload = req.get("payload") or {}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "payload must be an object"}

    try:
        with HUB.lock:
            swap = HUB.ensure(kind)
            out = HUB.worker.request(
                {
                    "kind": kind,
                    "image_b64": payload.get("image_b64"),
                    "cam": payload.get("cam", 0),
                    "prompt": payload.get("prompt"),
                }
            )
    except LoadTimeout as exc:
        return {"ok": False, "error": f"load_timeout: {exc}"}
    except Exception as exc:  # noqa: BLE001
        log(f"[infer] {kind} failed: {exc!r}")
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    if not out.get("ok", False):
        return {"ok": False, "error": out.get("error", "worker returned not ok")}

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    log(
        f"[infer] kind={kind} resident={HUB.resident} latency_ms={latency_ms} "
        f"infer_ms={out.get('infer_ms')} load_s={swap['load_s']:.2f} "
        f"unload_s={swap['unload_s']:.2f} swapped={swap['swapped']} "
        f"prompt={payload.get('prompt')!r}"
    )
    return {
        "ok": True,
        "kind": kind,
        "result": out["result"],
        "latency_ms": latency_ms,
        "usable_for_motion": False,
        "reason": VLA_REASON if kind == "vla" else WORLD_REASON,
    }


def main() -> None:
    os.makedirs(HUB_DIR, exist_ok=True)
    log(f"model-hub starting on {HOST}:{PORT} pid={os.getpid()}")
    log(f"gpus at start: {gpu_usage()}")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True

    def _stop(signum, _frame):
        log(f"signal {signum} received, shutting down")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        server.serve_forever()
    finally:
        HUB.shutdown()
        server.server_close()
        log("model-hub stopped")


if __name__ == "__main__":
    main()
