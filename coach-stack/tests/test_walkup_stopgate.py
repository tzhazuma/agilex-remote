"""tpose_walkup 的 KWS 求停门契约。

只测纯函数与降级路径：不碰底盘、不开麦克风、不申请租约。
"""
import importlib.util
import os
import sys
import tempfile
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

    def test_jpeg_size_parsing(self):
        def make(w, h):
            return (b"\xff\xd8" + b"\xff\xc0" + (0x0011).to_bytes(2, "big")
                    + b"\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
                    + b"\x00" * 32)
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "x.jpg")
            with open(p, "wb") as fh:
                fh.write(make(640, 480))
            self.assertEqual(self.m.jpeg_size(p), (640, 480))

    def test_frame_size_scales_the_pixel_threshold(self):
        """腕部相机是 640x480，「像框>=200px 算距离合适」必须按比例缩放。"""
        def make(w, h):
            return (b"\xff\xd8" + b"\xff\xc0" + (0x0011).to_bytes(2, "big")
                    + b"\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big")
                    + b"\x00" * 32)
        self.m.FRAME_W, self.m.FRAME_H = 1280.0, 720.0
        self.m.CX = 640.0
        self.m.CLOSE_BOX_PX = 200
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "y.jpg")
            with open(p, "wb") as fh:
                fh.write(make(640, 480))
            self.m.apply_frame_size(p)
            self.assertEqual(self.m.FRAME_H, 480.0)
            self.assertEqual(self.m.CX, 320.0)
            self.assertEqual(self.m.CLOSE_BOX_PX, 133)   # 200 * 480/720


if __name__ == "__main__":
    unittest.main()
