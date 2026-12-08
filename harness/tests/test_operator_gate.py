#!/usr/bin/env python3
"""Offline tests for the operator-presence gate (bridge.py).

Motion preflight must refuse when the operator heartbeat is stale or
missing, unless HARNESS_TEST_MODE=1. Run:
    python -m unittest tests.test_operator_gate -v
"""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import bridge
import skills as SK


def fake_status():
    return {"estop": False, "lease": {"held": False, "generation": 1},
            "arms": []}


class OperatorGateTest(unittest.TestCase):
    def setUp(self):
        self._orig_status = SK.get_status
        SK.get_status = fake_status
        self._orig_tm = bridge.TEST_MODE
        self._orig_last = bridge._OPERATOR["last"]
        bridge.TEST_MODE = False
        bridge._OPERATOR["last"] = None

    def tearDown(self):
        SK.get_status = self._orig_status
        bridge.TEST_MODE = self._orig_tm
        bridge._OPERATOR["last"] = self._orig_last

    def test_motion_refused_without_heartbeat(self):
        spec = {"name": "point_at", "motion": True}
        st, err = bridge.preflight(spec)
        self.assertIsNone(st)
        self.assertIn("operator absent", err)

    def test_motion_ok_after_heartbeat(self):
        bridge._OPERATOR["last"] = time.time()
        spec = {"name": "point_at", "motion": True}
        st, err = bridge.preflight(spec)
        self.assertIsNotNone(st)
        self.assertIsNone(err)

    def test_stale_heartbeat_refused(self):
        bridge._OPERATOR["last"] = time.time() - 60
        spec = {"name": "point_at", "motion": True}
        st, err = bridge.preflight(spec)
        self.assertIsNone(st)
        self.assertIn("operator absent", err)

    def test_readonly_needs_no_operator(self):
        spec = {"name": "person_pose", "motion": False}
        st, err = bridge.preflight(spec)
        self.assertIsNotNone(st)

    def test_test_mode_bypasses(self):
        bridge.TEST_MODE = True
        spec = {"name": "point_at", "motion": True}
        st, err = bridge.preflight(spec)
        self.assertIsNotNone(st)


if __name__ == "__main__":
    unittest.main()
