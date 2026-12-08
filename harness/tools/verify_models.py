#!/usr/bin/env python3
"""One-shot acceptance for the model-fusion layer, run on the robot.

For each backend skill: propose -> commit -> print the parts that matter
(ok / latency / advisory flags / blocked reason). Read-only throughout.
"""
import json
import sys
import urllib.request

BRIDGE = "http://127.0.0.1:8790"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=90):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BRIDGE + path, data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        # the bridge returns 500 when a skill ran but reported ok:false;
        # the receipt is still in the body and is the useful part
        try:
            return json.loads(exc.read().decode())
        finally:
            exc.close()


def run(skill, args, timeout=90):
    try:
        p = call("/propose", {"skill": skill, "args": args})
    except Exception as exc:
        return {"skill": skill, "stage": "propose", "ok": False, "error": repr(exc)}
    if not p.get("ok"):
        return {"skill": skill, "stage": "propose", "ok": False, "error": p.get("error")}
    try:
        c = call("/commit", {"proposal_id": p["proposal_id"]}, timeout=timeout)
    except Exception as exc:
        return {"skill": skill, "stage": "commit", "ok": False, "error": repr(exc)}
    r = (c.get("receipt") or {}).get("result") or {}
    return {"skill": skill, "ok": bool(c.get("ok")), "latency_ms": r.get("latency_ms"),
            "advisory_only": r.get("advisory_only"), "usable_for_motion": r.get("usable_for_motion"),
            "blocked_reason": (r.get("blocked_reason") or "")[:60],
            "error": (r.get("error") or "")[:70],
            "result_keys": sorted((r.get("result") or {}).keys()) if isinstance(r.get("result"), dict) else None}


CASES = [
    ("model_health", {}),
    ("vlm_query", {"cam": 4, "task": "board_visible"}),
    ("vla_propose", {"cam": 0}),
    ("wm_evaluate", {"cam": 4, "prompt": "pick up the board"}),
    ("mocap_analyze", {"cam": 12, "frames": 4}),
]


def main():
    rows = [run(s, a) for s, a in CASES]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    bad = [r for r in rows if not r["ok"]]
    print("\nsummary: %d/%d ok" % (len(rows) - len(bad), len(rows)), file=sys.stderr)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
