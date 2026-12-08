#!/usr/bin/env python3
"""Patch bridge.py: action queue endpoints, ticket confirmation, origin
provenance, state-step recording. Idempotent."""
import py_compile

P = "bridge.py"
src = open(P, encoding="utf-8").read()
if "ActionQueue" in src:
    print("already patched")
    raise SystemExit(0)

# 1) imports + instances
old = 'import skills as SK\n\nHERE = os.path.dirname(os.path.abspath(__file__))\nRUNS = os.path.join(HERE, "runs")\nAUDIT = os.path.join(HERE, "audit.jsonl")'
new = '''import skills as SK
import queueing
import tickets

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, "runs")
AUDIT = os.path.join(HERE, "audit.jsonl")'''
assert old in src
src = src.replace(old, new, 1)

old = '_lock = threading.Lock()\n_proposals = {}'
new = '''_lock = threading.Lock()
_proposals = {}
ACTIONS = None   # initialised in main()'''
assert old in src
src = src.replace(old, new, 1)

# 2) capture_step helper + origin in execute
old = '''def execute(prop_id):
    with _lock:
        prop = _proposals.get(prop_id)'''
new = '''def capture_step(out_dir, step_idx, command, result, elapsed_s):
    """State-step recording (RoboAgentLab record()): one JSONL line + a
    step_NNNN/ dir. Images are disk-only, never returned inline."""
    states = os.path.join(out_dir, "states.jsonl")
    rec = {"step_idx": step_idx, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "command": command, "result_ok": bool((result or {}).get("ok")),
           "elapsed_s": round(elapsed_s, 3)}
    with open(states, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\\n")


def execute(prop_id, ticket=None, origin=None):
    with _lock:
        prop = _proposals.get(prop_id)'''
assert old in src
src = src.replace(old, new, 1)

# 3) ticket check right after validate in execute
old = '''    spec, err = validate(prop["skill"], prop["args"])
    if err:
        return 400, {"ok": False, "error": err}
    st, err = preflight(spec)'''
new = '''    spec, err = validate(prop["skill"], prop["args"])
    if err:
        return 400, {"ok": False, "error": err}
    if spec.get("ticket_required"):
        ok, why = tickets.consume(ticket, spec["name"])
        if not ok:
            audit("commit_refused", proposal=prop_id, skill=spec["name"],
                  reason="ticket: %s" % why)
            return 409, {"ok": False, "error": "ticket required: %s" % why}
    st, err = preflight(spec)'''
assert old in src
src = src.replace(old, new, 1)

# 4) receipt gains origin; execute captures a state step
old = '''    result = SK.run_skill(spec["name"], prop["args"], out_dir, lease=lease)
        if result.get("ok"):'''
# careful with indentation - the actual line is inside try with 8 spaces
old = '''        result = SK.run_skill(spec["name"], prop["args"], out_dir, lease=lease)
        if result.get("ok"):'''
new = '''        result = SK.run_skill(spec["name"], prop["args"], out_dir, lease=lease)
        capture_step(out_dir, 0, {"skill": spec["name"], "args": prop["args"]},
                     result, time.time() - started)
        if result.get("ok"):'''
assert old in src
src = src.replace(old, new, 1)

old = '''    receipt = {
        "run_id": run_id, "proposal_id": prop_id, "skill": spec["name"],'''
new = '''    receipt = {
        "run_id": run_id, "proposal_id": prop_id, "skill": spec["name"],
        "origin": origin or prop.get("origin"),'''
assert old in src
src = src.replace(old, new, 1)

# 5) GET endpoints: /actions, /planned_end
old = '''        if path == "/runs":'''
new = '''        if path == "/actions":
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
        if path == "/runs":'''
assert old in src
src = src.replace(old, new, 1)

# 6) POST /propose reads X-Origin; POST /enqueue; /commit passes ticket+origin
old = '''        if path == "/propose":
            skill = body.get("skill")
            args = body.get("args") or {}'''
new = '''        if path == "/enqueue":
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
            args = body.get("args") or {}'''
assert old in src
src = src.replace(old, new, 1)

old = '''            prop = {"skill": skill, "args": args,
                    "expires_at": time.time() + TTL_S,'''
new = '''            prop = {"skill": skill, "args": args, "origin": origin,
                    "expires_at": time.time() + TTL_S,'''
assert old in src
src = src.replace(old, new, 1)

old = '''        if path == "/commit":
            pid = body.get("proposal_id")
            if not pid:
                return self._json(400, {"ok": False, "error": "proposal_id required"})
            code, payload = execute(pid)
            return self._json(code, payload)'''
new = '''        if path == "/commit":
            pid = body.get("proposal_id")
            if not pid:
                return self._json(400, {"ok": False, "error": "proposal_id required"})
            code, payload = execute(pid, ticket=body.get("ticket"),
                                    origin=body.get("origin"))
            return self._json(code, payload)'''
assert old in src
src = src.replace(old, new, 1)

# 7) Handler needs bridge_audit + ACTIONS init in main
old = '''    def log_message(self, fmt, *a):
        pass'''
new = '''    def log_message(self, fmt, *a):
        pass

    def bridge_audit(self, kind, **kw):
        audit(kind, **kw)'''
assert old in src
src = src.replace(old, new, 1)

old = '''def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)'''
new = '''def main():
    global ACTIONS
    ACTIONS = queueing.ActionQueue(__import__("types").SimpleNamespace(
        validate=validate, preflight=preflight, RUNS=RUNS))
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)'''
assert old in src
src = src.replace(old, new, 1)

open(P, "w", encoding="utf-8").write(src)
py_compile.compile(P, doraise=True)
print("bridge.py patched + compiles")
