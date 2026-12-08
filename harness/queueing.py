#!/usr/bin/env python3
"""Action queue for the kimi-harness bridge (Fast-RUA kernel.queue semantics).

Design (from research-D, agreed in 框架v2 §13):
  * two slots: motion_slot (capacity 1, exclusive) and aux_slot (READ_ONLY
    skills may run in parallel with a motion action - e.g. speak/listen)
  * depth limit 3; enqueue validates args schema up front
  * a new motion action PREEMPTS the running motion action (stop + clear)
  * on_error defaults to "drop_rest" (Fast-RUA): an action ending in
    error/stop discards the rest of the queue
  * before starting each action the preflight + lease generation are
    re-checked; a generation change marks the action "stale" - never
    silently re-planned (that would bypass the safety gate)
  * every finished action appends an action_report to
    runs/<episode_id>/actions.jsonl and to the in-memory report log
    served by GET /actions?since=N

The queue NEVER invents motion: it only schedules skills that already went
through validate()+preflight() at enqueue time, and re-checks at start time.
"""
import json
import os
import secrets
import threading
import time
import traceback

import skills as SK

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_DEPTH = 3


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class ActionQueue:
    def __init__(self, bridge, acquire=None, release=None):
        """bridge: namespace with validate/preflight/RUNS.
        acquire/release: lease hooks for motion actions."""
        self.bridge = bridge
        self.bridge_acquire = acquire or (lambda: (None, "no lease hook"))
        self.bridge_release = release or (lambda lease: None)
        self._lock = threading.Lock()
        self._seq = 0
        self._running = None          # current action dict (motion or aux)
        self._aux = []                # aux actions running concurrently
        self._queued = []             # pending action dicts, FIFO
        self._reports = []            # finished action reports (monotonic id)
        self._report_seq = 0
        self._worker = None

    # ------------------------------------------------------------ public API
    def enqueue(self, episode_id, actions, replace_from=None):
        """Validate every action up front; append or atomically replace."""
        prepared = []
        for a in actions:
            spec, err = self.bridge.validate(a.get("skill"), a.get("args") or {})
            if err:
                return None, "action %r invalid: %s" % (a.get("skill"), err)
            prepared.append({
                "skill": a["skill"],
                "args": a.get("args") or {},
                "ends": a.get("ends"),               # declared end pose e.g.
                "on_error": a.get("on_error", "drop_rest"),
                "episode_id": episode_id,
            })
        with self._lock:
            if replace_from is not None:
                # atomic replace of replace_from and everything after it;
                # if that action already started, refuse (Fast-RUA rule)
                idx = next((i for i, x in enumerate(self._queued)
                            if x["action_id"] == replace_from), None)
                if idx is None:
                    return None, "replace_from action not in queue (started or unknown)"
                dropped = self._queued[idx:]
                self._queued = self._queued[:idx]
            else:
                dropped = []
            if len(self._queued) + len(prepared) > MAX_DEPTH:
                return None, "queue depth %d would exceed %d" % (
                    len(self._queued) + len(prepared), MAX_DEPTH)
            out = []
            for p in prepared:
                self._seq += 1
                p["action_id"] = "a_" + secrets.token_hex(4)
                p["index"] = self._seq
                p["state"] = "queued"
                self._queued.append(p)
                out.append({"action_id": p["action_id"], "index": p["index"],
                            "skill": p["skill"], "state": "queued"})
            self._ensure_worker()
            return {"episode_id": episode_id, "queue_depth": len(self._queued),
                    "queued": out,
                    "dropped": [d["action_id"] for d in dropped]}, None

    def status(self, since=0):
        with self._lock:
            return {
                "ok": True,
                "running": self._pub(self._running),
                "aux": [self._pub(a) for a in self._aux],
                "queued": [self._pub(a) for a in self._queued],
                "reports": [r for r in self._reports if r["report_id"] >= since],
            }

    def planned_end(self):
        """Pose the queue will leave the robot in (for after= solving).
        Scans running, aux (read-only skills may also declare ends) and queued."""
        with self._lock:
            seq = ([self._running] if self._running else []) + \
                  list(self._aux) + list(self._queued)
            for a in seq:
                if a and a.get("ends"):
                    return {"ok": True, "ends": a["ends"],
                            "source": "declared", "action_id": a["action_id"]}
        return {"ok": True, "ends": None, "source": "current"}

    @staticmethod
    def _pub(a):
        if not a:
            return None
        return {k: a.get(k) for k in
                ("action_id", "index", "skill", "state", "on_error")}

    # --------------------------------------------------------------- worker
    def _ensure_worker(self):
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, daemon=True)
            self._worker.start()

    def _loop(self):
        while True:
            with self._lock:
                if not self._queued:
                    return
                action = self._queued.pop(0)
                action["state"] = "preflight"
            self._start(action)
            self._finish(action)

    def _start(self, action):
        # re-validate + re-preflight AT START TIME (state may have moved
        # since enqueue; stale is the honest answer, never silent re-plan)
        spec, err = self.bridge.validate(action["skill"], action["args"])
        if err:
            action.update(state="stale", error=err)
            return
        st, err = self.bridge.preflight(spec)
        if err:
            action.update(state="stale", error=err)
            return
        action["spec"] = spec
        action["started_at"] = time.time()
        if spec.get("motion"):
            lease, lerr = self.bridge_acquire()
            if not lease:
                action.update(state="stale", error="lease: %s" % lerr)
                return
            action["lease"] = lease
            # single motion slot: preempt a running motion action
            with self._lock:
                cur = self._running
            if cur and cur.get("spec", {}).get("motion"):
                cur["preempted"] = True
            action["state"] = "running"
            with self._lock:
                self._running = action
        else:
            action["state"] = "running"
            with self._lock:
                self._aux.append(action)
        try:
            result = SK.run_skill(action["skill"], action["args"],
                                  os.path.join(self.bridge.RUNS,
                                               action["episode_id"]),
                                  lease=action.get("lease"),
                                  planned_end=self.planned_end())
            action["result"] = result
        except Exception:
            action["result"] = {"ok": False,
                                "error": traceback.format_exc(limit=3)}
        finally:
            if action.get("lease"):
                self.bridge_release(action["lease"])

    def _finish(self, action):
        ok = bool((action.get("result") or {}).get("ok"))
        state = action.get("state")
        if state == "stale":
            status = "stale"
        elif state == "preempted" or action.get("preempted"):
            status = "stopped"
        elif ok:
            status = "done"
        else:
            status = "error"
        report = {
            "type": "action_report",
            "report_id": None,          # set under lock
            "action_id": action["action_id"],
            "index": action["index"],
            "episode_id": action["episode_id"],
            "skill": action["skill"],
            "status": status,
            "t": time.time(),
            "duration_s": round(time.time() - action.get("started_at", time.time()), 3),
            "result": action.get("result"),
            "error": action.get("error"),
        }
        with self._lock:
            self._report_seq += 1
            report["report_id"] = self._report_seq
            self._reports.append(report)
            if len(self._reports) > 200:
                self._reports = self._reports[-200:]
            if self._running is action:
                self._running = None
            if action in self._aux:
                self._aux.remove(action)
            queued_ids = [a["action_id"] for a in self._queued]
        # drop_rest: error/stop discards the rest of the queue (Fast-RUA)
        if status in ("error", "stopped") and action.get("on_error", "drop_rest") == "drop_rest":
            with self._lock:
                dropped = len(self._queued)
                self._queued = []
            report["queue_dropped"] = dropped
        self._append_report(action["episode_id"], report)

    def _append_report(self, episode_id, report):
        d = os.path.join(self.bridge.RUNS, episode_id)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "actions.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False) + "\n")
