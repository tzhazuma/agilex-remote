#!/usr/bin/env python3
"""Model-fusion skills: VLA, world model, motion capture.

All three are **advisory**. None of them can produce a motor command:
  * pi0.5 emits action chunks in its training normalisation, not Piper joints
  * FastWAM emits LIBERO 7-DoF end-effector deltas and has no Piper checkpoint
  * GVHMR emits SMPL body parameters, which are not a robot state at all

So each skill returns `advisory_only: true` and `usable_for_motion: false`
together with an explicit reason, and bridge's motion preflight never reads
these fields. This is a policy boundary in code, not a comment.
"""
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request

import skills as SK

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.path.join(HERE, "models.json")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# a cold call may have to evict one model and load another (~26 s + ~65 s)
INFLIGHT_TIMEOUT_S = 180.0

_ADVICE = {
    "vla": ("pi0.5 action chunks are in training normalisation; no Piper "
            "normalisation statistics or policy transform are installed"),
    "world": ("FastWAM emits LIBERO 7-DoF end-effector deltas; no Piper "
              "checkpoint exists, so the output is not a joint command"),
    "mocap": ("SMPL body parameters describe a human, not the robot; there is "
              "no retargeting stage in this harness"),
}


def _models():
    with open(MODELS, encoding="utf-8") as f:
        return json.load(f)


def _pick(kind, name=None):
    cfg = _models()
    if name:
        b = cfg["backends"].get(name)
        if b is None:
            return None, "unknown backend %r" % name
    else:
        b = next((v for v in cfg["backends"].values() if v.get("kind") == kind), None)
        if b is None:
            return None, "no backend registered for kind %r" % kind
    if b.get("kind") != kind:
        return None, "backend %r serves kind %r, not %r" % (name, b.get("kind"), kind)
    return b, None


def _post(url, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    started = time.time()
    try:
        with OPENER.open(req, timeout=timeout) as r:
            payload = json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        return None, "backend http %s" % exc.code, time.time() - started
    except urllib.error.URLError as exc:
        return None, "backend unreachable: %s" % getattr(exc, "reason", exc), time.time() - started
    except Exception as exc:
        return None, "backend error: %r" % exc, time.time() - started
    return payload, None, time.time() - started


def _frame_b64(cam):
    jpg = SK.get_frame(int(cam))
    if not jpg or jpg[:2] != b"\xff\xd8":
        return None
    return base64.b64encode(jpg).decode()


def _advice(kind, result, out_dir, name):
    blocked = bool(result.get("usable_for_motion") is False) or bool(result.get("executable") is False)
    return {
        "ok": True,
        "kind": kind,
        "backend": name,
        "advisory_only": True,
        "clearance_proof": False,
        "usable_for_motion": False,
        "executable": False,
        "blocked_reason": _ADVICE[kind],
        "backend_claims": {k: result.get(k) for k in
                           ("usable_for_motion", "executable", "reason", "simulated")},
        "result": result,
    }


def skill_vla_propose(out_dir, args):
    cam = int(args.get("cam", 0))
    task = args.get("task", "grasp_board")
    b, err = _pick("vla", args.get("backend"))
    if err:
        return {"ok": False, "error": err}
    img = _frame_b64(cam)
    if img is None:
        return {"ok": False, "error": "no jpeg from cam %d" % cam}
    body = {"kind": "vla", "schema_version": 1, "task": task,
            "payload": {"image_b64": img, "cam": cam}}
    res, err, dt = _post(b["url"] + "/infer", body, INFLIGHT_TIMEOUT_S)
    if err:
        return {"ok": False, "error": err}
    if not isinstance(res, dict):
        return {"ok": False, "error": "backend returned non-object"}
    out = _advice("vla", res, out_dir, b.get("model"))
    out["latency_ms"] = int(dt * 1000)
    out["resident_after"] = res.get("resident")
    SK._save(out_dir, "vla_propose.json", out)
    return out


def skill_wm_evaluate(out_dir, args):
    cam = int(args.get("cam", 4))
    prompt = str(args.get("prompt", "pick up the board"))[:120]
    b, err = _pick("world", args.get("backend"))
    if err:
        return {"ok": False, "error": err}
    img = _frame_b64(cam)
    if img is None:
        return {"ok": False, "error": "no jpeg from cam %d" % cam}
    body = {"kind": "world", "schema_version": 1, "task": "predict_actions",
            "payload": {"image_b64": img, "prompt": prompt, "cam": cam}}
    res, err, dt = _post(b["url"] + "/infer", body, INFLIGHT_TIMEOUT_S)
    if err:
        return {"ok": False, "error": err}
    if not isinstance(res, dict):
        return {"ok": False, "error": "backend returned non-object"}
    out = _advice("world", res, out_dir, b.get("model"))
    out["latency_ms"] = int(dt * 1000)
    out["resident_after"] = res.get("resident")
    SK._save(out_dir, "wm_evaluate.json", out)
    return out


def skill_mocap_analyze(out_dir, args):
    """Analyse a short frame sequence for human pose.

    Frames come from the *current episode directory* on the robot, because that
    is the only place the harness has a time-ordered sequence. Nothing here is
    wired into control.
    """
    n = int(args.get("frames", 8))
    if not 2 <= n <= 16:
        return {"ok": False, "error": "frames must be 2..16"}
    cam = int(args.get("cam", 12))
    b, err = _pick("mocap", args.get("backend"))
    if err:
        return {"ok": False, "error": err}
    frames = []
    for _ in range(n):
        b64 = _frame_b64(cam)
        if b64 is None:
            return {"ok": False, "error": "no jpeg from cam %d" % cam}
        frames.append(b64)
        time.sleep(0.05)
    body = {"kind": "mocap", "schema_version": 1, "task": "body_pose",
            "payload": {"frames_b64": frames, "fps": 15, "cam": cam}}
    res, err, dt = _post(b["url"] + "/infer", body, INFLIGHT_TIMEOUT_S)
    if err:
        return {"ok": False, "error": err}
    if not isinstance(res, dict):
        return {"ok": False, "error": "backend returned non-object"}
    out = _advice("mocap", res, out_dir, b.get("model"))
    out["latency_ms"] = int(dt * 1000)
    out["frames_sent"] = len(frames)
    SK._save(out_dir, "mocap_analyze.json", out)
    return out


def skill_model_health(out_dir, args):
    cfg = _models()
    rows = []
    for name, b in cfg["backends"].items():
        started = time.time()
        try:
            with OPENER.open(b["url"] + "/health", timeout=3.0) as r:
                d = json.loads(r.read().decode())
            rows.append({"backend": name, "kind": b.get("kind"), "url": b["url"],
                         "ok": bool(d.get("ok")), "mode": d.get("mode"),
                         "models": d.get("models") or d.get("model"),
                         "latency_ms": int((time.time() - started) * 1000)})
        except Exception as exc:
            if hasattr(exc, "close"):
                try:
                    exc.close()
                except Exception:
                    pass
            rows.append({"backend": name, "kind": b.get("kind"), "url": b["url"],
                         "ok": False, "error": str(getattr(exc, "reason", exc))[:80]})
    return {"ok": True, "backends": rows,
            "note": "health only; nothing here authorises motion"}


READ_ONLY = {
    "vla_propose": skill_vla_propose,
    "wm_evaluate": skill_wm_evaluate,
    "mocap_analyze": skill_mocap_analyze,
    "model_health": skill_model_health,
}
MOTION = {}
