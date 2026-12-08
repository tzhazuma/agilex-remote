#!/usr/bin/env python3
"""Real Qwen3.5-4B runner for model_server.py.

model_server.py invokes::

    <VLM_PYTHON> runner.py --model <VLM_MODEL> --task <task>
    stdin  = base64 image (ASCII, no newline required)
    stdout = one JSON object matching the task schema
    stderr = human-readable diagnostics

Two roles in one file:

  client  (default)   the process model_server.py spawns. It reads the image
                      from stdin, forwards it to a resident daemon and prints
                      the answer. It starts the daemon on first use, so the
                      model is loaded once instead of once per request.
  daemon  (--serve)   loads the model on cuda:0 and answers newline-delimited
                      JSON over 127.0.0.1:$VLM_DAEMON_PORT.

Deploy note: model_server.py always runs ``<backend dir>/runner.py``, so on the
server runner_real.py must also exist as runner.py (see README-5090.md).

This file is the only place torch/transformers is imported.
"""
import argparse
import base64
import fcntl
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("VLM_DAEMON_PORT", "8799"))
HOST = "127.0.0.1"
LOG_PATH = os.environ.get("VLM_LOG", os.path.join(HERE, "infer_log.jsonl"))
DEVICE = os.environ.get("VLM_DEVICE", "cuda:0")
MAX_NEW_TOKENS = int(os.environ.get("VLM_MAX_NEW_TOKENS", "200"))
CLIENT_TIMEOUT_S = float(os.environ.get("VLM_CLIENT_TIMEOUT", "240"))
TASKS = ("board_visible", "person_present", "scene_summary")

# model_server.py rejects any answer containing "<digits><unit>" anywhere,
# including inside a free-text summary.
METRIC_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:mm|cm|毫米|厘米|米|m\b)", re.IGNORECASE)

BOARD = ("the large flat white panel carrying a black/white checkerboard grid of "
         "square fiducial markers (ArUco / AprilTag style)")

PROMPTS = {
    "board_visible": """You are the perception module of a fixed offboard camera.
Decide whether the TARGET is visible in this image.

TARGET: %s. Only that panel counts; a plain wall, a screen, a table or a robot
part is not the target.

Answer with exactly one JSON object, no markdown, no extra keys:
{"present": true or false, "bbox": [x1, y1, x2, y2], "bearing": "left" or "center" or "right", "confidence": 0.0 to 1.0}

Rules:
- bbox is normalized to this image: origin at the TOP-LEFT, every value between 0 and 1.
- The box must cover the whole visible part of the board, not only the markers.
- bearing: "left" if the bbox centre x < 0.4, "right" if > 0.6, otherwise "center".
- If the board is not visible: "present": false and bbox [0, 0, 1, 1].
- Never mention or output a distance, meters, centimeters or any unit.
Output only the JSON object.""" % BOARD,

    "person_present": """You are the perception module of a fixed offboard camera.
Decide whether a HUMAN BEING is visible in this image.

TARGET: a person (head, torso, arms or legs of a human). Robot arms, grippers,
cables, screens, chairs and posters are NOT a person.

Answer with exactly one JSON object, no markdown, no extra keys:
{"present": true or false, "bbox": [x1, y1, x2, y2], "bearing": "left" or "center" or "right", "confidence": 0.0 to 1.0}

Rules:
- bbox is normalized to this image: origin at the TOP-LEFT, every value between 0 and 1.
- If no person is visible: "present": false and bbox [0, 0, 1, 1].
- bearing: "left" if the bbox centre x < 0.4, "right" if > 0.6, otherwise "center".
- Never mention or output a distance, meters, centimeters or any unit.
Output only the JSON object.""",

    "scene_summary": """You are the perception module of a fixed offboard camera.
Describe the workspace in one short sentence and locate the TARGET.

TARGET: %s.

Answer with exactly one JSON object, no markdown, no extra keys:
{"summary": "one short sentence about the workspace", "bbox": [x1, y1, x2, y2], "bearing": "left" or "center" or "right", "confidence": 0.0 to 1.0}

Rules:
- summary: at most 25 words, plain description of what is in the workspace.
- bbox is the TARGET board, normalized to this image, origin TOP-LEFT, values 0..1.
- If the board is not visible: bbox [0, 0, 1, 1] and say so in the summary.
- bearing: "left" if the bbox centre x < 0.4, "right" if > 0.6, otherwise "center".
- Never mention or output a distance, meters, centimeters or any unit.
Output only the JSON object.""" % BOARD,
}

RETRY_SUFFIX = ("\n\nYour previous answer was not a valid JSON object. "
                "Reply again with the JSON object only, starting with { and ending with }.")


# --------------------------------------------------------------------------- #
# answer normalisation
# --------------------------------------------------------------------------- #
def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def bearing_of(bbox):
    cx = (bbox[0] + bbox[2]) / 2.0
    return "left" if cx < 0.4 else ("right" if cx > 0.6 else "center")


def normalise_bbox(raw, width, height):
    """-> [x1,y1,x2,y2] in 0..1, or None if unusable."""
    if isinstance(raw, dict):
        vals = [raw.get(k) for k in ("x1", "y1", "x2", "y2")]
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals = list(raw)
    else:
        return None
    out = []
    for v in vals:
        if not _is_num(v):
            try:
                v = float(str(v).strip().rstrip("%"))
            except Exception:
                return None
        out.append(float(v))
    top = max(out)
    if top <= 1.5:
        pass
    elif top <= 101.0:
        # likely percent
        out = [v / 100.0 for v in out]
    elif top <= 1005.0:
        # Qwen's native bbox_2d scale: 0..1000 over the image, regardless of
        # the real pixel size.  Observed for real: [0, 0, 1000, 690].
        out = [v / 1000.0 for v in out]
    elif width and height:
        # last resort: real pixel coordinates
        out = [out[0] / width, out[1] / height, out[2] / width, out[3] / height]
    x1, y1, x2, y2 = [min(max(v, 0.0), 1.0) for v in out]
    if x1 > x2:
        x1, x2 = x2, x1
    if y1 > y2:
        y1, y2 = y2, y1
    if x2 - x1 < 1e-3:
        x1, x2 = max(0.0, x1 - 0.005), min(1.0, x2 + 0.005)
    if y2 - y1 < 1e-3:
        y1, y2 = max(0.0, y1 - 0.005), min(1.0, y2 + 0.005)
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        return None
    return [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)]


def extract_json(text):
    if not text:
        return None
    body = text.strip()
    body = re.sub(r"^```[a-zA-Z]*\s*", "", body)
    body = re.sub(r"\s*```\s*$", "", body)
    for cand in (body, None):
        if cand is None:
            m = re.search(r"\{.*\}", body, re.S)
            cand = m.group(0) if m else None
        if not cand:
            continue
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def scrub_units(text):
    text = METRIC_RE.sub("some distance", text)
    return METRIC_RE.sub("", text).strip()


def build_answer(task, obj, width, height):
    """Turn the model's raw dict into the exact schema model_server.py validates."""
    if task == "scene_summary":
        summary = obj.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            summary = "workspace view; no reliable description from the model"
        summary = scrub_units(summary)[:400] or "workspace view"
        bbox = normalise_bbox(obj.get("bbox"), width, height) or [0.0, 0.0, 1.0, 1.0]
        conf = obj.get("confidence")
        conf = float(conf) if _is_num(conf) else 0.5
        conf = min(max(conf, 0.0), 1.0)
        return {"summary": summary, "bbox": bbox, "bearing": bearing_of(bbox),
                "confidence": round(conf, 3)}

    present = obj.get("present")
    if isinstance(present, str):
        present = present.strip().lower() in ("true", "yes", "1")
    if not isinstance(present, bool):
        present = bool(obj.get("visible", False)) if isinstance(obj.get("visible"), bool) else False
    bbox = normalise_bbox(obj.get("bbox"), width, height)
    if not present or bbox is None:
        # No localized region to point at: report the whole frame, like the stub.
        present = present and bbox is not None
        bbox = [0.0, 0.0, 1.0, 1.0]
    conf = obj.get("confidence")
    conf = float(conf) if _is_num(conf) else 0.5
    conf = min(max(conf, 0.0), 1.0)
    return {"present": present, "bbox": bbox, "bearing": bearing_of(bbox),
            "confidence": round(conf, 3)}


# --------------------------------------------------------------------------- #
# model side (daemon)
# --------------------------------------------------------------------------- #
def _load(model_path):
    import torch
    from transformers import AutoModelForImageTextToText, AutoProcessor

    idx = 0
    if ":" in DEVICE:
        idx = int(DEVICE.split(":")[1])
    t0 = time.perf_counter()
    processor = AutoProcessor.from_pretrained(model_path)
    kwargs = dict(device_map={"": idx}, low_cpu_mem_usage=True)
    try:
        model = AutoModelForImageTextToText.from_pretrained(
            model_path, dtype=torch.bfloat16, **kwargs)
    except TypeError:
        model = AutoModelForImageTextToText.from_pretrained(
            model_path, torch_dtype=torch.bfloat16, **kwargs)
    model.eval()
    load_s = time.perf_counter() - t0
    return processor, model, load_s, idx


def _render(processor, image, task, retry=False):
    text = PROMPTS[task] + (RETRY_SUFFIX if retry else "")
    messages = [{"role": "user", "content": [
        {"type": "image", "image": image},
        {"type": "text", "text": text},
    ]}]
    for extra in ({"enable_thinking": False}, {}):
        try:
            return processor.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True, **extra)
        except TypeError:
            continue
    raise RuntimeError("apply_chat_template rejected every known signature")


def _generate(processor, model, idx, image, task, retry):
    import torch

    prompt = _render(processor, image, task, retry)
    t0 = time.perf_counter()
    inputs = processor(text=[prompt], images=[image], return_tensors="pt", padding=True)
    inputs = {k: (v.to(idx) if hasattr(v, "to") else v) for k, v in inputs.items()}
    torch.cuda.synchronize()
    t_pre = time.perf_counter()
    with torch.inference_mode():
        out = model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS,
                             do_sample=False, temperature=None, top_p=None, top_k=None)
    torch.cuda.synchronize()
    gen_s = time.perf_counter() - t_pre
    new_ids = out[:, inputs["input_ids"].shape[1]:]
    text = processor.batch_decode(new_ids, skip_special_tokens=True)[0]
    return text, (t_pre - t0) * 1000.0, gen_s * 1000.0, int(new_ids.shape[1])


def _log(rec):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def serve(args):
    import torch
    from PIL import Image

    processor, model, load_s, idx = _load(args.model)
    print(json.dumps({"event": "loaded", "model": args.model, "load_s": round(load_s, 2),
                      "device": args.device, "dtype": str(model.dtype),
                      "vram_alloc_gib": round(torch.cuda.memory_allocated(idx) / 2**30, 2)}),
          flush=True)
    # warm-up so the first real request does not pay kernel autotuning
    try:
        warm = Image.new("RGB", (448, 448), (127, 127, 127))
        _generate(processor, model, idx, warm, "board_visible", False)
    except Exception as exc:
        print(json.dumps({"event": "warmup_failed", "error": repr(exc)}), flush=True)

    lock = threading.Lock()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, args.port))
    srv.listen(8)
    print(json.dumps({"event": "listening", "port": args.port}), flush=True)

    def handle(conn):
        try:
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = conn.recv(1 << 20)
                if not chunk:
                    break
                buf += chunk
            req = json.loads(buf.decode("utf-8") or "{}")
            task = req.get("task")
            if task not in TASKS:
                raise ValueError("unknown task %r" % (task,))
            raw_img = base64.b64decode(req["image_b64"], validate=True)
            image = Image.open(io.BytesIO(raw_img)).convert("RGB")
            w, h = image.size
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "task": task,
                   "image_px": [w, h], "image_bytes": len(raw_img)}
            with lock:
                text, pre_ms, gen_ms, ntok = _generate(processor, model, idx, image, task, False)
                obj = extract_json(text)
                rec.update(raw=text.strip(), preprocess_ms=round(pre_ms, 1),
                           generate_ms=round(gen_ms, 1), new_tokens=ntok, retry=False)
                if obj is None:
                    text2, pre2, gen2, ntok2 = _generate(processor, model, idx, image, task, True)
                    rec.update(raw_retry=text2.strip(), retry=True,
                               preprocess_ms=round(pre2, 1), generate_ms=round(gen2, 1),
                               new_tokens=ntok2)
                    text, obj = text2, extract_json(text2)
            if obj is None:
                rec["error"] = "no JSON in model output"
                _log(rec)
                conn.sendall((json.dumps({"ok": False, "error": rec["error"],
                                          "raw": text[:800]}, ensure_ascii=False) + "\n").encode())
                return
            answer = build_answer(task, obj, w, h)
            rec.update(model_obj=obj, answer=answer)
            _log(rec)
            conn.sendall((json.dumps({"ok": True, "answer": answer,
                                      "meta": {"preprocess_ms": rec["preprocess_ms"],
                                               "generate_ms": rec["generate_ms"],
                                               "new_tokens": rec["new_tokens"],
                                               "retry": rec["retry"]}},
                                     ensure_ascii=False) + "\n").encode())
        except Exception as exc:
            try:
                conn.sendall((json.dumps({"ok": False, "error": "%s: %s"
                                          % (type(exc).__name__, exc)}) + "\n").encode())
            except Exception:
                pass
        finally:
            conn.close()

    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


# --------------------------------------------------------------------------- #
# client side (what model_server.py spawns)
# --------------------------------------------------------------------------- #
def _connect(timeout=1.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((HOST, PORT))
        return s
    except OSError:
        s.close()
        return None


def _spawn_daemon(model):
    logf = open(os.path.join(HERE, "daemon.log"), "ab")
    env = dict(os.environ)
    env.setdefault("CUDA_VISIBLE_DEVICES", "0")
    env.setdefault("HF_HUB_OFFLINE", "1")
    env.setdefault("TRANSFORMERS_OFFLINE", "1")
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), "--serve",
         "--model", model, "--port", str(PORT), "--device", DEVICE],
        stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
        start_new_session=True, env=env, cwd=HERE)


def client(args):
    raw = sys.stdin.buffer.read()
    b64 = raw.decode("ascii", "replace").strip()
    if not b64:
        sys.stderr.write("runner_real: empty image on stdin\n")
        return 2
    payload = json.dumps({"task": args.task, "image_b64": b64}).encode()

    sock = _connect()
    if sock is None:
        lock_path = os.path.join(tempfile.gettempdir(), "kimi-vlm-daemon-%d.lock" % PORT)
        with open(lock_path, "a+") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            sock = _connect()
            if sock is None:
                sys.stderr.write("runner_real: starting daemon (cold start, loading model)\n")
                _spawn_daemon(args.model)
            deadline = time.time() + CLIENT_TIMEOUT_S
            while sock is None and time.time() < deadline:
                time.sleep(0.5)
                sock = _connect()
            fcntl.flock(lk, fcntl.LOCK_UN)
        if sock is None:
            sys.stderr.write("runner_real: daemon did not come up within %.0fs "
                             "(see daemon.log)\n" % CLIENT_TIMEOUT_S)
            return 3

    t0 = time.perf_counter()
    sock.settimeout(CLIENT_TIMEOUT_S)
    sock.sendall(payload + b"\n")
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = sock.recv(1 << 20)
        if not chunk:
            break
        buf += chunk
    sock.close()
    rtt_ms = (time.perf_counter() - t0) * 1000.0
    try:
        resp = json.loads(buf.decode("utf-8"))
    except Exception:
        sys.stderr.write("runner_real: daemon sent unparsable reply: %r\n" % buf[:300])
        return 4
    if not resp.get("ok"):
        sys.stderr.write("runner_real: %s\nraw=%r\n"
                         % (resp.get("error"), str(resp.get("raw"))[:600]))
        return 5
    sys.stderr.write("runner_real: rtt_ms=%.1f %s\n" % (rtt_ms, json.dumps(resp.get("meta"))))
    sys.stdout.write(json.dumps(resp["answer"], ensure_ascii=False))
    sys.stdout.flush()
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--task", default=None)
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--device", default=DEVICE)
    args = ap.parse_args()
    if args.serve:
        return serve(args)
    if args.task not in TASKS:
        sys.stderr.write("runner_real: --task must be one of %s\n" % (list(TASKS),))
        return 2
    return client(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
