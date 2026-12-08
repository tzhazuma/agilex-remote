#!/usr/bin/env python3
"""Advisory VLM skills: ask a vision backend for a small structured answer.

Backend contract (``POST {url}/infer``, timeout 12 s)::

    request   {"image_b64": "...", "task": "...", "schema_version": 1}
    response  the result object itself; its key set must be exactly
              TASK_SCHEMAS[task] (the single tolerated extra is
              ``"simulated": bool``, which stub backends must set)

The answer is advisory only.  A VLM output is never evidence that the
workspace is clear, so every response carries ``advisory_only: true`` and
``clearance_proof: false``, and these skills are registered read-only.  They
must never be used to gate motion.
"""
import base64
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request

import skills as SK

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS_PATH = os.path.join(HERE, "models.json")

SCHEMA_VERSION = 1
# a cold backend must load the model first (~17 s observed); warm calls are 2-5 s
INFER_TIMEOUT_S = 120.0
HEALTH_TIMEOUT_S = 3.0
MAX_RAW_CHARS = 300

# field kind -> validation rule applied in validate_result()
TASK_SCHEMAS = {
    "board_visible": {"present": "bool", "bbox": "bbox",
                      "bearing": "bearing", "confidence": "confidence"},
    "person_present": {"present": "bool", "bbox": "bbox",
                       "bearing": "bearing", "confidence": "confidence"},
    "scene_summary": {"summary": "str", "bbox": "bbox",
                      "bearing": "bearing", "confidence": "confidence"},
}

# provenance marker emitted by the stub backend; never a numeric claim.
OPTIONAL_KEYS = {"simulated"}

# Metric units are banned from this channel: pixel coordinates only.
METRIC_RE = re.compile(r"\d+\s*(?:mm|cm|毫米|厘米|米)", re.IGNORECASE)

ADVISORY_NOTE = "advisory model output; not a clearance proof and not motion evidence"


class ValidationError(Exception):
    pass


class BackendError(Exception):
    def __init__(self, message, raw=""):
        super().__init__(message)
        self.message = message
        self.raw = raw


def get_frame(cam):
    """Indirection so tests can replace the camera with fixed bytes."""
    return SK.get_frame(cam)


def _save(out_dir, name, payload):
    return SK._save(out_dir, name, payload)


def _ensure_dir(out_dir):
    os.makedirs(out_dir, exist_ok=True)


def _write_text(out_dir, name, text):
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
        f.write(text)


def _clip(text):
    return (text or "")[:MAX_RAW_CHARS]


def load_models(path=None):
    with open(path or MODELS_PATH, encoding="utf-8") as f:
        models = json.load(f)
    if not isinstance(models.get("backends"), dict) or not models["backends"]:
        raise ValueError("models.json defines no backends")
    return models


def _resolve_backend(models, name):
    name = name or models.get("default")
    cfg = (models.get("backends") or {}).get(name)
    if not isinstance(cfg, dict) or not cfg.get("url"):
        raise ValueError("unknown backend %r" % (name,))
    return name, str(cfg["url"]).rstrip("/"), cfg.get("model")


# proxy-free opener: these are loopback/LAN addresses, never via HTTP_PROXY
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post(url, body, timeout):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    return _read(req, timeout)


def _get(url, timeout):
    return _read(urllib.request.Request(url, method="GET"), timeout)


def _read(req, timeout):
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except Exception:
            payload = b""
        raise BackendError("backend HTTP %d" % exc.code,
                           payload.decode("utf-8", "replace"))
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise BackendError("backend timeout after %.1fs" % timeout, "")
        raise BackendError("backend unreachable: %s" % (exc.reason,), "")
    except (socket.timeout, TimeoutError):
        raise BackendError("backend timeout after %.1fs" % timeout, "")
    except Exception as exc:
        raise BackendError("backend request failed: %r" % (exc,), "")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_bbox(bbox):
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        raise ValidationError("bbox must be a 4-element array")
    if not all(_is_num(v) for v in bbox):
        raise ValidationError("bbox values must be numbers")
    x1, y1, x2, y2 = [float(v) for v in bbox]
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        raise ValidationError("bbox out of range: need 0<=x1<x2<=1 and 0<=y1<y2<=1")
    return (x1 + x2) / 2.0


def _bearing_for(cx):
    if cx < 0.4:
        return "left"
    if cx > 0.6:
        return "right"
    return "center"


def validate_result(task, obj):
    """Raise ValidationError unless ``obj`` is a legal answer for ``task``."""
    schema = TASK_SCHEMAS.get(task)
    if schema is None:
        raise ValidationError("unknown task %r" % (task,))
    if not isinstance(obj, dict):
        raise ValidationError("result is not a JSON object")

    keys = set(obj)
    missing = set(schema) - keys
    if missing:
        raise ValidationError("missing keys: %s" % ", ".join(sorted(missing)))
    extra = keys - set(schema) - OPTIONAL_KEYS
    if extra:
        raise ValidationError("unexpected keys: %s" % ", ".join(sorted(extra)))
    if "simulated" in obj and not isinstance(obj["simulated"], bool):
        raise ValidationError("field 'simulated' must be a boolean")

    for field, kind in sorted(schema.items()):
        val = obj[field]
        if kind == "bool":
            if not isinstance(val, bool):
                raise ValidationError("field %r must be a boolean" % field)
        elif kind == "str":
            if not isinstance(val, str) or not val.strip():
                raise ValidationError("field %r must be a non-empty string" % field)
        elif kind == "confidence":
            if not _is_num(val) or not (0.0 <= float(val) <= 1.0):
                raise ValidationError("confidence invalid: must be a number in [0,1]")
        elif kind == "bbox":
            cx = _check_bbox(val)
            bearing = obj.get("bearing")
            if bearing not in ("left", "center", "right"):
                raise ValidationError("bearing must be one of left/center/right")
            expected = _bearing_for(cx)
            if bearing != expected:
                raise ValidationError(
                    "bearing mismatch: bbox center %.3f implies %r, got %r"
                    % (cx, expected, bearing))

    leak = METRIC_RE.search(json.dumps(obj, ensure_ascii=False))
    if leak:
        raise ValidationError(
            "metric leak: %r looks like a metric distance; only normalized pixels allowed"
            % leak.group(0))

    return obj


def _fail(error, raw=""):
    return {"ok": False, "error": error, "raw": _clip(raw)}


def skill_vlm_query(out_dir, args):
    started = time.time()
    try:
        cam = int(args["cam"])
        task = args["task"]
    except Exception:
        return _fail("args: 'cam' and 'task' are required")
    if task not in TASK_SCHEMAS:
        return _fail("args: unknown task %r" % (task,))

    try:
        models = load_models()
        backend, url, _model = _resolve_backend(models, args.get("backend"))
    except Exception as exc:
        return _fail("config: %s" % exc)

    try:
        jpg = get_frame(cam)
    except Exception as exc:
        return _fail("frame: cam %d unavailable: %r" % (cam, exc))
    if not jpg or len(jpg) < 2 or jpg[:2] != b"\xff\xd8":
        return _fail("frame: cam %d did not return a JPEG" % cam)

    try:
        _ensure_dir(out_dir)
        _save(out_dir, "vlm_cam%d.jpg" % cam, jpg)
    except Exception as exc:
        return _fail("artifacts: %s" % exc)

    payload = {"image_b64": base64.b64encode(jpg).decode("ascii"),
               "task": task, "schema_version": SCHEMA_VERSION}
    try:
        raw_bytes = _post(url + "/infer", payload, INFER_TIMEOUT_S)
    except BackendError as exc:
        text = exc.raw
        if text:
            try:
                _write_text(out_dir, "vlm_%s_cam%d_raw.txt" % (task, cam), text)
            except Exception:
                pass
        return _fail(exc.message, text)

    raw_text = raw_bytes.decode("utf-8", "replace")
    try:
        _write_text(out_dir, "vlm_%s_cam%d_raw.txt" % (task, cam), raw_text)
    except Exception:
        pass

    try:
        obj = json.loads(raw_text)
    except Exception:
        return _fail("backend returned non-JSON", raw_text)
    if not isinstance(obj, dict):
        return _fail("backend returned non-object JSON", raw_text)

    try:
        validate_result(task, obj)
    except ValidationError as exc:
        return _fail("result invalid: %s" % exc, raw_text)

    try:
        _save(out_dir, "vlm_%s_cam%d_result.json" % (task, cam), obj)
    except Exception:
        pass

    return {
        "ok": True,
        "task": task,
        "cam": cam,
        "result": obj,
        "latency_ms": int(round((time.time() - started) * 1000)),
        "backend": backend,
        "simulated": bool(obj.get("simulated", False)),
        "advisory_only": True,
        "clearance_proof": False,
        "note": ADVISORY_NOTE,
    }


def skill_vlm_health(out_dir, args):
    try:
        models = load_models()
    except Exception as exc:
        return {"ok": False, "error": "config: %s" % exc, "backends": []}

    entries = []
    for name, cfg in (models.get("backends") or {}).items():
        url = str((cfg or {}).get("url") or "").rstrip("/")
        started = time.time()
        entry = {"name": name, "url": url, "ok": False,
                 "model": (cfg or {}).get("model"), "latency_ms": None}
        try:
            body = _get(url + "/health", HEALTH_TIMEOUT_S)
            info = json.loads(body.decode("utf-8", "replace"))
            if not isinstance(info, dict):
                raise ValueError("health payload is not an object")
            entry["ok"] = bool(info.get("ok", True))
            entry["model"] = info.get("model") or entry["model"]
            for key in ("mode", "simulated", "schema_version"):
                if key in info:
                    entry[key] = info[key]
            if not entry["ok"]:
                entry["error"] = "backend reports not ok"
        except BackendError as exc:
            entry["error"] = exc.message
        except Exception as exc:
            entry["error"] = repr(exc)
        entry["latency_ms"] = int(round((time.time() - started) * 1000))
        entries.append(entry)

    return {
        "ok": True,
        "backends": entries,
        "healthy": sum(1 for e in entries if e["ok"]),
        "total": len(entries),
        "advisory_only": True,
    }


READ_ONLY_SKILLS = {"vlm_query": skill_vlm_query, "vlm_health": skill_vlm_health}
