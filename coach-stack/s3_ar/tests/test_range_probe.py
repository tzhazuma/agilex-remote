"""range_probe 的像高-距离换算（纯函数，不碰机器人）。"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "range_probe.py")


def load():
    spec = importlib.util.spec_from_file_location("range_probe_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["range_probe_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


class ImpliedDistanceTest(unittest.TestCase):
    def test_recovers_the_new_distance_from_height_growth(self):
        rp = load()
        h0, d0, moved = 200.0, 3.0, 0.2
        h1 = h0 * d0 / (d0 - moved)          # 走到 2.8 m 时的像高
        self.assertAlmostEqual(rp.implied_distance(h0, h1, moved), 2.8, places=2)

    def test_tiny_growth_is_not_trusted(self):
        rp = load()
        self.assertIsNone(rp.implied_distance(200.0, 201.0, 0.2))

    def test_shrinking_person_is_not_trusted(self):
        rp = load()
        self.assertIsNone(rp.implied_distance(200.0, 180.0, 0.2))

    def test_missing_inputs(self):
        rp = load()
        self.assertIsNone(rp.implied_distance(None, 210.0, 0.2))
        self.assertIsNone(rp.implied_distance(200.0, None, 0.2))
        self.assertIsNone(rp.implied_distance(200.0, 210.0, 0.0))


if __name__ == "__main__":
    unittest.main()
