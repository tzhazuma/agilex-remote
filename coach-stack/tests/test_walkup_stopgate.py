"""tpose_walkup 的 KWS 求停门契约。

只测纯函数与降级路径：不碰底盘、不开麦克风、不申请租约。
"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(HERE, "s3_ar", "tpose_walkup.py")


def load():
    spec = importlib.util.spec_from_file_location("tpose_walkup_under_test", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GuardedCmdTest(unittest.TestCase):
    def setUp(self):
        self.m = load()

    def test_passthrough_when_not_stopped(self):
        self.assertFalse(self.m.VOICE_STOP.is_set())
        self.assertEqual(self.m.guarded_cmd({"lin": 0.1, "ang": -0.12}), (0.1, -0.12))

    def test_zero_when_voice_stop(self):
        self.m.VOICE_STOP.set()
        try:
            self.assertEqual(self.m.guarded_cmd({"lin": 0.1, "ang": -0.12}), (0.0, 0.0))
        finally:
            self.m.VOICE_STOP.clear()

    def test_start_stop_gate_degrades_without_voice_package(self):
        """语音包不可用时必须返回 None 而不是抛异常，否则会把实验卡死。"""
        missing = object()
        saved = sys.modules.get("voice", missing)
        sys.modules["voice"] = None          # 让 import 一定失败
        try:
            gate = self.m.start_stop_gate()
        finally:
            if saved is missing:
                sys.modules.pop("voice", None)
            else:
                sys.modules["voice"] = saved
        self.assertIsNone(gate)


if __name__ == "__main__":
    unittest.main()
