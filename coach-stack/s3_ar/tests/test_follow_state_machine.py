#!/usr/bin/env python3
"""Offline tests for the follow/viewpoint state machine."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import follow_state_machine as FSM


class FollowTest(unittest.TestCase):
    def _run(self, mode, cycles):
        cfg = FSM.Config(viewpoint_mode=mode)
        st = FSM.State()
        acts = []
        for perc in cycles:
            st, a = FSM.decide(st, perc, cfg, now=perc.get("t", 0.0))
            acts.append(a)
        return st, acts

    def test_find_phase_scans_when_person_missing(self):
        _, acts = self._run("active", [{"person_found": False}] * 4)
        self.assertTrue(all(abs(a["chassis"]["ang"]) > 0 for a in acts))
        self.assertTrue(all(a["chassis"]["lin"] == 0 for a in acts))

    def test_approach_then_observe(self):
        st, acts = self._run("active", [
            {"person_found": True, "distance_m": 3.0, "azimuth_deg": 5.0},
            {"person_found": True, "distance_m": 2.2, "azimuth_deg": 3.0},
            {"person_found": True, "distance_m": 1.6, "azimuth_deg": 1.0}])
        self.assertEqual(st.phase, FSM.OBSERVE)
        self.assertGreater(acts[0]["chassis"]["lin"], 0)
        self.assertEqual(acts[2]["chassis"]["lin"], 0)

    def test_never_gets_closer_than_min_distance(self):
        cfg = FSM.Config(min_distance_m=1.0, standoff_m=1.8)
        st = FSM.State()
        st, a = FSM.decide(st, {"person_found": True, "distance_m": 0.7,
                                "azimuth_deg": 0.0}, cfg)
        self.assertEqual(a["chassis"]["lin"], 0)
        self.assertEqual(a["chassis"]["ang"], 0)

    def test_speed_is_capped(self):
        cfg = FSM.Config(max_lin=0.25, max_ang=0.3)
        st = FSM.State()
        st, a = FSM.decide(st, {"person_found": True, "distance_m": 3.0,
                                "azimuth_deg": 90.0}, cfg)
        self.assertLessEqual(a["chassis"]["lin"], 0.25)
        self.assertLessEqual(abs(a["chassis"]["ang"]), 0.3)

    def test_fixed_mode_does_not_move_when_occluded(self):
        cfg = FSM.Config(viewpoint_mode="fixed")
        st = FSM.State(phase=FSM.OBSERVE)
        st, a = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                "azimuth_deg": 0.0, "visible_joint": "left_elbow",
                                "joint_visible": False}, cfg)
        self.assertEqual(a["chassis"]["lin"], 0)
        self.assertEqual(a["chassis"]["ang"], 0)
        self.assertTrue(a["say"])

    def test_follow_fixed_angle_keeps_rotating_towards_preset(self):
        cfg = FSM.Config(viewpoint_mode="follow_fixed_angle", preset_angle_deg=0.0)
        st = FSM.State(phase=FSM.OBSERVE)
        st, a = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                "azimuth_deg": 20.0, "visible_joint": "left_elbow",
                                "joint_visible": False}, cfg)
        self.assertNotEqual(a["chassis"]["ang"], 0)   # keeps tracking the angle
        self.assertEqual(a["chassis"]["lin"], 0)     # but does not step aside

    def test_active_mode_steps_aside_when_occluded(self):
        cfg = FSM.Config(viewpoint_mode="active")
        st = FSM.State(phase=FSM.OBSERVE)
        st, a = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                "azimuth_deg": 10.0, "visible_joint": "left_elbow",
                                "joint_visible": False}, cfg)
        self.assertNotEqual(a["chassis"]["ang"], 0)
        self.assertEqual(st.viewpoint, "side_right")

    def test_hint_respects_min_gap(self):
        cfg = FSM.Config(min_gap_s=4.0)
        st = FSM.State(phase=FSM.OBSERVE)
        st, a1 = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                 "hint": "左臂再抬一点"}, cfg, now=10.0)
        self.assertEqual(a1["say"], "左臂再抬一点")
        st, a2 = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                 "hint": "再高一点"}, cfg, now=12.0)
        self.assertIsNone(a2["say"])                 # too soon
        st, a3 = FSM.decide(st, {"person_found": True, "distance_m": 1.7,
                                 "hint": "再高一点"}, cfg, now=15.0)
        self.assertEqual(a3["say"], "再高一点")       # gap passed

    def test_lost_person_returns_to_find(self):
        cfg = FSM.Config(lost_patience=3)
        st = FSM.State(phase=FSM.OBSERVE)
        for _ in range(3):
            st, a = FSM.decide(st, {"person_found": False}, cfg)
        self.assertEqual(st.phase, FSM.FIND)


if __name__ == "__main__":
    unittest.main()
