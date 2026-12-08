#!/usr/bin/env python3
"""Read-only voice skills: ``speak`` and ``listen``.

Neither skill takes the control lease or commands motion.  They are thin
adapters over the optional local ``voice`` package (sherpa-onnx TTS/ASR per
framework §13).  When that package - or its model files - is missing, both
return a normal, non-fatal result::

    {"ok": false, "error": "voice not configured", "text": ...}

so the catalog can register the skills before the voice stack is deployed.

``stop_gate`` (the KWS "停 / 别动 / 等一下" gate) is registered here for
discoverability but is deliberately **not executable through the bridge**.

Framework §13.2 item 3: stop_gate is the "subtractive bypass" - the only path
allowed to skip propose/commit, because it only silences, freezes or retracts.
It is issued directly by ``voice/kws_gate.py`` on the robot host and must
fail safe in <300 ms.  Routing it through propose/commit would add a round
trip and defeat the point, so ``skill_stop_gate`` refuses and never acts.
"""
import inspect
import os
import time

import skills as SK

_NOT_CONFIGURED = "voice not configured"


def _backend():
    """Import the local voice package. Returns (module, error_text)."""
    try:
        import voice  # type: ignore
    except Exception as exc:
        return None, repr(exc)
    return voice, None


def _pick(module, names):
    for name in names:
        fn = getattr(module, name, None)
        if callable(fn):
            return fn
    return None


def _call_optional(fn, *args, **kwargs):
    """Call into the voice package without assuming an exact signature."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    if "timeout_s" in sig.parameters:
        return fn(*args, **kwargs)
    kwargs.pop("timeout_s", None)
    return fn(*args, **kwargs)


def skill_speak(out_dir, args):
    """Say ``text`` out loud via the local voice package.

    Read-only with respect to the robot: no lease, no motion.  TTS text is
    never allowed to contain the stop-gate keywords (framework §13.2 item 2:
    no AEC, so a spoken "停" would be picked up as a stop command).
    """
    text = str(args.get("text", "")).strip()
    if not text:
        return {"ok": False, "error": "missing argument text"}
    banned = [w for w in ("停", "别动", "等一下") if w in text]
    if banned:
        return {"ok": False, "error": "tts text contains stop-gate keyword(s): %s"
                % ", ".join(banned), "text": text}
    mod, err = _backend()
    if mod is None:
        out = {"ok": False, "error": _NOT_CONFIGURED, "text": text,
               "detail": err, "motion_performed": False}
        SK._save(out_dir, "speak.json", out)
        return out
    fn = _pick(mod, ("speak", "tts", "synthesize"))
    if fn is None:
        out = {"ok": False, "error": _NOT_CONFIGURED, "text": text,
               "detail": "voice package has no speak/tts entry point",
               "motion_performed": False}
        SK._save(out_dir, "speak.json", out)
        return out
    t0 = time.time()
    try:
        result = fn(text)
    except Exception as exc:
        out = {"ok": False, "error": _NOT_CONFIGURED, "text": text,
               "detail": repr(exc), "motion_performed": False}
        SK._save(out_dir, "speak.json", out)
        return out
    out = {"ok": True, "text": text, "elapsed_s": round(time.time() - t0, 3),
           "motion_performed": False,
           "backend": result if isinstance(result, dict) else {"returned": repr(result)}}
    SK._save(out_dir, "speak.json", out)
    return out


def skill_listen(out_dir, args):
    """Listen for one utterance and return the transcript.

    Read-only: microphone capture only, no lease, no motion.  Returns the
    same ``voice not configured`` shape when the ASR stack is absent.
    """
    try:
        timeout_s = float(args.get("timeout_s", 5.0))
    except (TypeError, ValueError):
        return {"ok": False, "error": "timeout_s must be a number"}
    timeout_s = min(30.0, max(0.5, timeout_s))
    mod, err = _backend()
    if mod is None:
        out = {"ok": False, "error": _NOT_CONFIGURED, "timeout_s": timeout_s,
               "detail": err, "motion_performed": False}
        SK._save(out_dir, "listen.json", out)
        return out
    fn = _pick(mod, ("listen", "asr", "transcribe"))
    if fn is None:
        out = {"ok": False, "error": _NOT_CONFIGURED, "timeout_s": timeout_s,
               "detail": "voice package has no listen/asr entry point",
               "motion_performed": False}
        SK._save(out_dir, "listen.json", out)
        return out
    t0 = time.time()
    try:
        result = _call_optional(fn, timeout_s=timeout_s)
    except Exception as exc:
        out = {"ok": False, "error": _NOT_CONFIGURED, "timeout_s": timeout_s,
               "detail": repr(exc), "motion_performed": False}
        SK._save(out_dir, "listen.json", out)
        return out
    out = {"ok": True, "timeout_s": timeout_s,
           "elapsed_s": round(time.time() - t0, 3), "motion_performed": False,
           "backend": result if isinstance(result, dict) else {"text": str(result)}}
    SK._save(out_dir, "listen.json", out)
    return out


def skill_stop_gate(out_dir, args):
    """Registered for documentation only - stop_gate is not a bridge skill.

    Framework §13.2 item 3 defines stop_gate as the single "subtractive
    bypass": ``voice/kws_gate.py`` issues it directly on the robot host
    (silence / freeze / retract, fail-safe <300 ms).  It never travels through
    propose/commit, so this function performs **no** action and always
    refuses.  Use the local KWS gate, not the HTTP API, to stop the robot.
    """
    return {
        "ok": False,
        "error": "stop_gate is a local subtractive bypass, not callable via propose/commit",
        "bypass": True,
        "executed": False,
        "motion_performed": False,
        "path": "voice/kws_gate.py on the robot host",
        "rule": "framework §13.2 item 3",
    }


READ_ONLY = {
    "speak": skill_speak,
    "listen": skill_listen,
    "stop_gate": skill_stop_gate,
}
MOTION = {}
