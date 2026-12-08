#!/usr/bin/env python3
"""kimi-harness bridge: propose/commit split for robot skills.

Endpoints (127.0.0.1:8790, JSON only):
  GET  /health          -> liveness + version + motion_enabled
  GET  /state           -> compact robot state (structured text for a planner)
  GET  /skills          -> skill catalog with parameter schemas
  POST /propose         -> {skill, args} validate only, returns proposal + TTL
  POST /commit          -> {proposal_id} execute the proposal (lease, audit, artifacts)
  GET  /runs?limit=N    -> recent run receipts

Design rules:
  * a proposal never executes; commit is a second, separate call
  * motion requires: catalog.motion_enabled, no E-STOP, no arm faults, free lease
  * read-only skills never take the lease
  * every call is appended to audit.jsonl with a hash of its arguments
"""
import hashlib
import json
import os
import secrets
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import skills as SK
import queueing
import tickets

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, "runs")
AUDIT = os.path.join(HERE, "audit.jsonl")
TTL_S = 120.0
PORT = 8790
CONTROLLER = "kimi-harness"
VERSION = "0.1.0"

os.makedirs(RUNS, exist_ok=True)
_lock = threading.Lock()
_proposals = {}
ACTIONS = None   # initialised in main()
_OPERATOR = {"last": None}   # research-D 借鉴 6: operator must be present
OPERATOR_MAX_AGE_S = float(os.environ.get("KIMI_OPERATOR_MAX_AGE_S", "30"))
TEST_MODE = os.environ.get("HARNESS_TEST_MODE") == "1"


def operator_age_s():
    if _OPERATOR["last"] is None:
        return None
    return time.time() - _OPERATOR["last"]


def operator_present():
    if TEST_MODE:
        return True
    age = operator_age_s()
    return age is not None and age <= OPERATOR_MAX_AGE_S


def catalog():
    with open(os.path.join(HERE, "catalog.json"), encoding="utf-8") as f:
        return json.load(f)


def motion_enabled():
    return bool(catalog().get("motion_enabled"))


def audit(kind, **kw):
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind}
    rec.update(kw)
    with open(AUDIT, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def arg_hash(skill, args):
    return hashlib.sha256(("%s|%s" % (skill, json.dumps(args, sort_keys=True))).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- validation
def _type_ok(v, spec_type):
    if spec_type == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if spec_type == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if spec_type == "boolean":
        return isinstance(v, bool)
    if spec_type == "array":
        return isinstance(v, list)
    if spec_type == "string":
        return isinstance(v, str)
    return True


def validate(skill_name, args):
    cat = catalog()
    spec = next((s for s in cat["skills"] if s["name"] == skill_name), None)
    if spec is None:
        return None, "unknown skill %r" % skill_name
    if not isinstance(args, dict):
        return None, "args must be an object"
    schema = spec.get("params") or {}
    props = schema.get("properties") or {}
    for key in args:
        if key not in props:
            return None, "unknown argument %r" % key
    for key in schema.get("required", []):
        if key not in args:
            return None, "missing required argument %r" % key
    for key, val in args.items():
        ps = props[key]
        if not _type_ok(val, ps.get("type")):
            return None, "argument %r has wrong type" % key
        if "enum" in ps and val not in ps["enum"]:
            return None, "argument %r outside enum" % key
        if ps.get("type") in ("integer", "number"):
            if "minimum" in ps and val < ps["minimum"]:
                return None, "argument %r below minimum" % key
            if "maximum" in ps and val > ps["maximum"]:
                return None, "argument %r above maximum" % key
        if ps.get("type") == "array":
            allowed = ps.get("items", {}).get("enum")
            if allowed and any(v not in allowed for v in val):
                return None, "argument %r has value outside enum" % key
    if spec.get("motion") and not motion_enabled():
        return None, "motion disabled in catalog.json"
    return spec, None


def preflight(spec):
    """Cheap state checks before allowing any execution."""
    try:
        st = SK.get_status()
    except Exception as exc:
        return None, "status unavailable: %r" % exc
    if st.get("estop"):
        return None, "E-STOP active"
    if spec.get("motion"):
        if not operator_present():
            return None, "operator absent (heartbeat age %s)" % operator_age_s()
        lease = st.get("lease") or {}
        if lease.get("held"):
            return None, "lease held by %r" % lease.get("controller")
        for a in st.get("arms", []):
            if sum(len(x) for x in (a.get("faults") or [])):
                return None, "arm %s has faults" % a.get("side")
            if not a.get("feedback_ok", True):
                return None, "arm %s feedback stale" % a.get("side")
    return st, None


class Heartbeat(threading.Thread):
    def __init__(self, lease):
        super().__init__(daemon=True)
        self.lease = lease
        self.stop = threading.Event()

    def run(self):
        while not self.stop.wait(5.0):
            try:
                SK.post("/api/lease/heartbeat", {}, lease=self.lease)
            except Exception:
                pass


def acquire_lease():
    r = SK.post("/api/lease/acquire", {"controller": CONTROLLER, "takeover": False})
    if not r.get("ok"):
        return None, r.get("error", "lease refused")
    return r.get("lease"), None


def release_lease(lease):
    try:
        SK.post("/api/lease/release", {"controller": CONTROLLER}, lease=lease)
    except Exception:
        pass


def capture_step(out_dir, step_idx, command, result, elapsed_s):
    """State-step recording (RoboAgentLab record()): one JSONL line + a
    step_NNNN/ dir. Images are disk-only, never returned inline."""
    states = os.path.join(out_dir, "states.jsonl")
    rec = {"step_idx": step_idx, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "command": command, "result_ok": bool((result or {}).get("ok")),
           "elapsed_s": round(elapsed_s, 3)}
    with open(states, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def execute(prop_id, ticket=None, origin=None):
    with _lock:
        prop = _proposals.get(prop_id)
    if prop is None:
        return 409, {"ok": False, "error": "unknown proposal"}
    if prop["expires_at"] < time.time():
        with _lock:
            _proposals.pop(prop_id, None)
        return 409, {"ok": False, "error": "proposal expired"}
    spec, err = validate(prop["skill"], prop["args"])
    if err:
        return 400, {"ok": False, "error": err}
    if spec.get("ticket_required"):
        ok, why = tickets.consume(ticket, spec["name"])
        if not ok:
            audit("commit_refused", proposal=prop_id, skill=spec["name"],
                  reason="ticket: %s" % why)
            return 409, {"ok": False, "error": "ticket required: %s" % why}
    st, err = preflight(spec)
    if err:
        return 409, {"ok": False, "error": err}
    if prop["state_lease_gen"] != (st.get("lease") or {}).get("generation"):
        return 409, {"ok": False, "error": "robot lease generation changed; re-propose"}

    run_id = time.strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(3)
    out_dir = os.path.join(RUNS, run_id)
    os.makedirs(out_dir, exist_ok=True)
    started = time.time()
    lease = None
    hb = None
    result = None
    try:
        if spec.get("motion"):
            lease, err = acquire_lease()
            if not lease:
                audit("commit_refused", proposal=prop_id, skill=spec["name"], reason=err)
                return 409, {"ok": False, "error": err}
            hb = Heartbeat(lease)
            hb.start()
        result = SK.run_skill(spec["name"], prop["args"], out_dir, lease=lease)
        capture_step(out_dir, 0, {"skill": spec["name"], "args": prop["args"]},
                     result, time.time() - started)
        if result.get("ok"):
            st2 = SK.get_status()
            result["state_after"] = SK.compact_status(st2)
    except Exception:
        result = {"ok": False, "error": traceback.format_exc(limit=3)}
    finally:
        if hb:
            hb.stop.set()
        if lease:
            release_lease(lease)
        with _lock:
            _proposals.pop(prop_id, None)

    receipt = {
        "run_id": run_id, "proposal_id": prop_id, "skill": spec["name"],
        "origin": origin or prop.get("origin"),
        "args": prop["args"], "motion": bool(spec.get("motion")),
        "duration_s": round(time.time() - started, 2),
        "result_ok": bool(result.get("ok")), "result": result,
        "controller": CONTROLLER, "version": VERSION,
    }
    with open(os.path.join(out_dir, "receipt.json"), "w", encoding="utf-8") as f:
        json.dump(receipt, f, ensure_ascii=False, indent=2)
    audit("commit", proposal=prop_id, skill=spec["name"], args_hash=arg_hash(spec["name"], prop["args"]),
          ok=receipt["result_ok"], run_id=run_id, duration_s=receipt["duration_s"])
    return (200 if receipt["result_ok"] else 500), {"ok": receipt["result_ok"], "receipt": receipt}


class Handler(BaseHTTPRequestHandler):
    server_version = "kimi-harness/" + VERSION

    def log_message(self, fmt, *a):
        pass

    def bridge_audit(self, kind, **kw):
        audit(kind, **kw)

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode())
        except Exception:
            return None

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._json(200, {"ok": True, "version": VERSION, "controller": CONTROLLER,
                                    "motion_enabled": motion_enabled(),
                                    "operator_heartbeat_age_s": operator_age_s(),
                                    "proposals": len(_proposals)})
        if path == "/state":
            try:
                return self._json(200, {"ok": True, "state": SK.compact_status(SK.get_status())})
            except Exception as exc:
                return self._json(503, {"ok": False, "error": repr(exc)})
        if path == "/skills":
            return self._json(200, {"ok": True, "catalog": catalog()})
        if path == "/actions":
            if ACTIONS is None:
                return self._json(503, {"ok": False, "error": "queue not up"})
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            since = 0
            for part in qs.split("&"):
                if part.startswith("since="):
                    since = int(part.split("=", 1)[1] or 0)
            return self._json(200, ACTIONS.status(since))
        if path == "/planned_end":
            if ACTIONS is None:
                return self._json(503, {"ok": False, "error": "queue not up"})
            return self._json(200, ACTIONS.planned_end())
        if path == "/runs":
            items = sorted(os.listdir(RUNS))[-10:]
            out = []
            for rid in reversed(items):
                p = os.path.join(RUNS, rid, "receipt.json")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as f:
                        r = json.load(f)
                    out.append({k: r.get(k) for k in
                                ("run_id", "skill", "args", "result_ok", "duration_s")})
            return self._json(200, {"ok": True, "runs": out})
        return self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._body()
        if body is None:
            return self._json(400, {"ok": False, "error": "invalid json"})
        if path == "/enqueue":
            if ACTIONS is None:
                return self._json(503, {"ok": False, "error": "queue not up"})
            ep = body.get("episode_id") or ("ep-" + time.strftime("%Y%m%d_%H%M%S"))
            out, err = ACTIONS.enqueue(ep, body.get("actions") or [],
                                       replace_from=body.get("replace_from"))
            if err:
                return self._json(409, {"ok": False, "error": err})
            self.bridge_audit("enqueue", episode=ep, depth=out["queue_depth"])
            return self._json(200, out)
        if path == "/propose":
            origin_hdr = self.headers.get("X-Origin")
            origin = None
            if origin_hdr:
                try:
                    origin = json.loads(origin_hdr)
                except Exception:
                    origin = {"raw": origin_hdr[:200]}
            skill = body.get("skill")
            args = body.get("args") or {}
            spec, err = validate(skill, args)
            if err:
                audit("propose_refused", skill=skill, args=args, reason=err)
                return self._json(400, {"ok": False, "error": err})
            st, err = preflight(spec)
            if err:
                audit("propose_refused", skill=skill, args=args, reason=err)
                return self._json(409, {"ok": False, "error": err})
            pid = "p_" + secrets.token_hex(6)
            prop = {"skill": skill, "args": args, "origin": origin,
                    "expires_at": time.time() + TTL_S,
                    "state_lease_gen": (st.get("lease") or {}).get("generation"),
                    "motion": bool(spec.get("motion"))}
            with _lock:
                _proposals[pid] = prop
            audit("propose", proposal=pid, skill=skill, args=args,
                  args_hash=arg_hash(skill, args), motion=prop["motion"])
            return self._json(200, {"ok": True, "proposal_id": pid,
                                    "skill": skill, "args": args,
                                    "motion": prop["motion"], "ttl_s": TTL_S,
                                    "args_hash": arg_hash(skill, args),
                                    "state": SK.compact_status(st)})
        if path == "/operator/heartbeat":
            _OPERATOR["last"] = time.time()
            audit("operator_heartbeat")
            return self._json(200, {"ok": True, "operator_age_s": 0.0})
        if path == "/commit":
            pid = body.get("proposal_id")
            if not pid:
                return self._json(400, {"ok": False, "error": "proposal_id required"})
            code, payload = execute(pid, ticket=body.get("ticket"),
                                    origin=body.get("origin"))
            return self._json(code, payload)
        return self._json(404, {"ok": False, "error": "not found"})


def main():
    global ACTIONS
    ACTIONS = queueing.ActionQueue(
        __import__("types").SimpleNamespace(validate=validate,
                                            preflight=preflight, RUNS=RUNS),
        acquire=acquire_lease, release=release_lease)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    audit("start", version=VERSION, port=PORT, motion_enabled=motion_enabled())
    print("kimi-harness bridge on 127.0.0.1:%d (motion_enabled=%s)" % (PORT, motion_enabled()),
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
