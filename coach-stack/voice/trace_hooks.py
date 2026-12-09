#!/usr/bin/env python3
"""与 s3_ar/trace.py 的 Trace 对接：语音相关事件的唯一出口。

事件（字段与 trace/1 schema 对齐）：
- utter_start(utter_id, text, phrase_count)
- utter_end(utter_id, truncated, played_ms, stop_latency_ms)
- user_speech(attribution, cls, text, asr_conf, near_field_ratio, latency_ms)
- stop_request(kw, src)
- hint_decided(target_joint, metric_id, text, policy, suppressed_by)

用法：
    from voice.trace_hooks import TraceHooks
    tr = TraceHooks.from_path("runs/trace.jsonl", ep="ep-0001")
    tr.stop_request("停", "kws")
trace=None 时所有方法都是 no-op，便于离线测试。

导入说明：s3_ar 不是包（无 __init__.py），这里先把仓库根加入 sys.path，
直接 import s3_ar.trace；失败时按文件路径用 importlib 加载，
保证在任意 cwd 下都能拿到同一个 Trace 类。
"""
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _load_trace_class():
    try:
        from s3_ar.trace import Trace
        return Trace
    except ImportError:
        path = os.path.join(_ROOT, "s3_ar", "trace.py")
        spec = importlib.util.spec_from_file_location("s3_ar_trace", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.Trace


Trace = _load_trace_class()

ALLOWED_ATTRIBUTION = ("student", "bystander", "unknown")
ALLOWED_CLS = ("stop_request", "barge_in", "backchannel", "side_talk",
               "noise")
ALLOWED_SRC = ("kws", "button", "remote")


class TraceHooks:
    """语音事件 -> Trace 的薄封装；trace 为空时全部 no-op。"""

    def __init__(self, trace=None):
        self.trace = trace

    @classmethod
    def from_path(cls, path, ep=None, task="human_coach", **kwargs):
        return cls(Trace(path, ep=ep, task=task, **kwargs))

    @property
    def enabled(self):
        return self.trace is not None

    def utter_start(self, utter_id, text, phrase_count=1):
        if self.trace is not None:
            return self.trace.utter(utter_id, text, phrase_count=phrase_count)
        return None

    def utter_end(self, utter_id, truncated, played_ms,
                  stop_latency_ms=None):
        if self.trace is not None:
            return self.trace.utter_end(utter_id, truncated, played_ms,
                                        stop_latency_ms=stop_latency_ms)
        return None

    def user_speech(self, attribution, cls, text, asr_conf=0.0,
                    near_field_ratio=None, latency_ms=None):
        if self.trace is None:
            return None
        attribution = (attribution if attribution in ALLOWED_ATTRIBUTION
                       else "unknown")
        cls = cls if cls in ALLOWED_CLS else "noise"
        return self.trace.user_speech(
            attribution, cls, text, asr_conf,
            near_field_ratio=near_field_ratio, latency_ms=latency_ms)

    def stop_request(self, kw, src="kws"):
        if self.trace is not None:
            return self.trace.stop_request(kw, src if src in ALLOWED_SRC
                                           else "kws")
        return None

    def hint_decided(self, target_joint=None, metric_id=None, text=None,
                     policy=None, suppressed_by=None):
        if self.trace is not None:
            return self.trace.hint_decided(
                target_joint, metric_id, text, policy,
                suppressed_by=suppressed_by)
        return None
