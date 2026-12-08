#!/usr/bin/env python3
"""Run one bridge skill: propose -> commit -> print the fields that matter."""
import json
import sys
import urllib.error
import urllib.request

B = "http://127.0.0.1:8790"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None, timeout=200):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(B + path, data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with OP.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        finally:
            exc.close()


def main():
    skill = sys.argv[1]
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    p = call("/propose", {"skill": skill, "args": args})
    if not p.get("ok"):
        print(json.dumps({"stage": "propose", "error": p.get("error")}, ensure_ascii=False))
        return 1
    c = call("/commit", {"proposal_id": p["proposal_id"]})
    r = (c.get("receipt") or {}).get("result") or {}
    keep = {k: r.get(k) for k in
            ("ok", "error", "steps", "before_deg", "after_deg", "moved_deg",
             "planned_m", "measured_m", "error_mm", "duration_s", "aborted",
             "lag_warning", "note", "resident_after") if r.get(k) is not None}
    out = {"skill": skill, "args": args, "commit_ok": bool(c.get("ok")), "result": keep}
    if r.get("state_after"):
        out["state_after"] = {"chassis": r["state_after"].get("chassis"),
                              "arms": {k: v["joints_deg"] for k, v in r["state_after"]["arms"].items()},
                              "grippers": {k: v["gripper_deg"] for k, v in r["state_after"]["arms"].items()}}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if c.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
