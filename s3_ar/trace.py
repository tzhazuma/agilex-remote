#!/usr/bin/env python3
"""过程事件记录（trace/1 schema）——PAMM + A-FAR + μ-Bench 落地。

设计要点（来自调研报告 research-E）：
- 信封与 bridge.py 的 audit() 兼容：{ts, kind, ...}，另加 ep/seq/stage/ver
- **arrived（到位）与 view_lost（失去视野）必须是两个独立事件**（A-FAR）：
  "到位了但脚出画"是站位失败，不是导航失败
- stop_request 是唯一允许绕过 propose/commit 的事件（只做减法：静音/冻结/撤回）
- hint_effect 让"说了但没学会"可测

用法：
    tr = Trace("/home/agilex/tpose_assist/runs/trace.jsonl", ep="ep-0001")
    tr.event("arrived", stage="approach", pose_err_m=0.06, dist_to_person_m=1.62)
聚合：
    python trace.py summarize trace.jsonl
"""
import json
import os
import sys
import threading
import time

VER = "trace/1"
STAGES = ("find", "approach", "observe", "hint", "confirm", "recover")

_lock = threading.Lock()


def _ts():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z") or time.strftime(
        "%Y-%m-%dT%H:%M:%S+0800")


class Trace:
    """Append-only JSONL event trace with (ep, seq) dedup keys."""

    def __init__(self, path, ep=None, task="human_coach", student_ref=None,
                 operator=None):
        self.path = path
        self.ep = ep or ("ep-" + time.strftime("%Y%m%d_%H%M%S"))
        self.seq = 0
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        if not os.path.exists(path):
            self.event("ep_start", stage="find", task=task,
                       student_ref=student_ref, consent=True, operator=operator)

    def event(self, kind, stage=None, **fields):
        if stage is not None and stage not in STAGES:
            raise ValueError("stage must be one of %s" % (STAGES,))
        with _lock:
            self.seq += 1
            rec = {"ts": _ts(), "ep": self.ep, "seq": self.seq,
                   "kind": kind, "ver": VER}
            if stage:
                rec["stage"] = stage
            rec.update(fields)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    # --- 常用事件快捷方法（必填字段见 docstring 表格）---------------------
    def person_detected(self, track_id, bbox, conf, src):
        return self.event("person_detected", "find", track_id=track_id,
                          bbox=bbox, conf=conf, src=src)

    def person_lost(self, track_id, gap_ms, last_bbox=None):
        return self.event("person_lost", "find", track_id=track_id,
                          gap_ms=gap_ms, last_bbox=last_bbox)

    def arrived(self, pose_err_m, yaw_err_deg, dist_to_person_m):
        return self.event("arrived", "approach", pose_err_m=pose_err_m,
                          yaw_err_deg=yaw_err_deg, dist_to_person_m=dist_to_person_m)

    def view_lost(self, src, reason, joints_missing):
        assert reason in ("occluded", "out_of_frame", "roll", "blur")
        return self.event("view_lost", "observe", src=src, reason=reason,
                          joints_missing=joints_missing)

    def view_restored(self, cvg, window_ms, joints_recovered):
        return self.event("view_restored", "observe", cvg=cvg,
                          window_ms=window_ms, joints_recovered=joints_recovered)

    def hint_decided(self, target_joint, metric_id, text, policy,
                     suppressed_by=None):
        return self.event("hint_decided", "observe", target_joint=target_joint,
                          metric_id=metric_id, text=text, policy=policy,
                          suppressed_by=suppressed_by)

    def utter(self, utter_id, text, phrase_count=1):
        self.event("utter_start", "hint", utter_id=utter_id, text=text,
                   phrase_count=phrase_count)

    def utter_end(self, utter_id, truncated, played_ms, stop_latency_ms=None):
        return self.event("utter_end", "hint", utter_id=utter_id,
                          truncated=truncated, played_ms=played_ms,
                          stop_latency_ms=stop_latency_ms)

    def user_speech(self, attribution, cls, text, asr_conf,
                    near_field_ratio=None, latency_ms=None):
        assert attribution in ("student", "bystander", "unknown")
        assert cls in ("stop_request", "barge_in", "backchannel",
                       "side_talk", "noise")
        return self.event("user_speech", "confirm", attribution=attribution,
                          cls=cls, text=text, asr_conf=asr_conf,
                          near_field_ratio=near_field_ratio,
                          latency_ms=latency_ms)

    def stop_request(self, kw, src):
        """唯一减法旁路事件：任意 stage 可发，只允许静音/冻结/撤回。"""
        assert src in ("kws", "button", "remote")
        return self.event("stop_request", None, kw=kw, src=src,
                          action="abort_audio+freeze_arm")

    def hint_effect(self, metric_id, before, after,
                    verdict):
        assert verdict in ("followed", "ignored", "unclear")
        return self.event("hint_effect", "confirm", metric_id=metric_id,
                          before=before, after=after, verdict=verdict)

    def recover_enter(self, trigger):
        assert trigger in ("view_lost_persist", "hint_ignored",
                           "gate_refused", "person_lost")
        return self.event("recover_enter", "recover", trigger=trigger)

    def recover_exit(self, cost_ms, method):
        assert method in ("reobserve", "reposition", "human_confirm", "give_up")
        return self.event("recover_exit", "recover", cost_ms=cost_ms,
                          method=method)

    def refuse(self, skill, reason, gate):
        return self.event("refuse", None, skill=skill, reason=reason, gate=gate)

    def ep_end(self, outcome, reason=None):
        assert outcome in ("completed", "aborted", "refused")
        return self.event("ep_end", None, outcome=outcome, reason=reason)


# ---------------------------------------------------------------- 聚合指标
def summarize(path):
    """7 个派生指标：失败发生在哪一步。"""
    eps = {}
    order = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            ep = r.get("ep", "?")
            if ep not in eps:
                eps[ep] = []
                order.append(ep)
            eps[ep].append(r)

    def stage_of(r):
        return r.get("stage") or "-"

    for ep in order:
        evs = eps[ep]
        kinds = [e["kind"] for e in evs]
        stages = set(stage_of(e) for e in evs)
        n_arr = kinds.count("arrived")
        # arrived 后 2s 内 view_lost
        ab = 0
        arr_t = [e for e in evs if e["kind"] == "arrived"]
        lost_t = [e for e in evs if e["kind"] == "view_lost"]
        for a in arr_t:
            ta = _parse_ts(a["ts"])
            if any(abs((_parse_ts(l["ts"]) - ta)) <= 2.0 for l in lost_t):
                ab += 1
        fails = sum(1 for e in evs if e["kind"] in ("refuse",)
                     or (e["kind"] == "ep_end" and e.get("outcome") != "completed"))
        rec_in = kinds.count("recover_enter")
        rec_ok = sum(1 for e in evs if e["kind"] == "recover_exit"
                     and e.get("method") != "give_up")
        he = [e for e in evs if e["kind"] == "hint_effect"]
        ignored = sum(1 for e in he if e.get("verdict") == "ignored")
        ue = [e for e in evs if e["kind"] == "utter_end" and e.get("truncated")]
        stops = [e.get("stop_latency_ms") for e in ue
                 if e.get("stop_latency_ms") is not None]
        print("== %s: %d events, stages=%s" % (ep, len(evs), sorted(stages)))
        print("   arrived=%d  arrived_but_blind=%d/%d" % (n_arr, ab, n_arr))
        print("   refuse/aborted=%d  recover_eff=%d/%d" % (fails, rec_ok, rec_in))
        if he:
            print("   hint_effect: %d, ignored=%d (%.0f%%)" %
                  (len(he), ignored, 100.0 * ignored / len(he)))
        if ue:
            print("   truncated=%d/%d  stop_p95=%s ms" %
                  (len(ue), kinds.count("utter_start"),
                   sorted(stops)[int(0.95 * (len(stops) - 1))] if stops else "?"))


def _parse_ts(s):
    try:
        return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0.0


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "summarize":
        summarize(sys.argv[2])
    else:
        print(__doc__)
