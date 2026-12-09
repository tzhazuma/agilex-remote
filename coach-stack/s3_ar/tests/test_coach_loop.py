#!/usr/bin/env python3
"""Offline tests for the coach loop (perception -> state machine -> action)."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import coach_loop


def kps_tpose(tpose=True):
    """Synthetic keypoints: a near-perfect T-Pose (or a bent left shoulder)."""
    ls, rs = (260, 240), (380, 240)
    k = {"nose": {"x": 320, "y": 120, "score": 0.9},
         "left_shoulder": {"x": ls[0], "y": ls[1], "score": 0.9},
         "right_shoulder": {"x": rs[0], "y": rs[1], "score": 0.9},
         "left_hip": {"x": 295, "y": 350, "score": 0.9},
         "right_hip": {"x": 345, "y": 350, "score": 0.9},
         "left_elbow": {"x": 200, "y": 240, "score": 0.9},
         "right_elbow": {"x": 440, "y": 240, "score": 0.9},
         "left_wrist": {"x": 140, "y": 240, "score": 0.9},
         "right_wrist": {"x": 500, "y": 240, "score": 0.9},
         "left_ankle": {"x": 295, "y": 460, "score": 0.9},
         "right_ankle": {"x": 345, "y": 460, "score": 0.9}}
    if not tpose:
        k["left_shoulder"] = {"x": 260, "y": 200, "score": 0.9}
    return k


class FakeClient:
    def __init__(self):
        self.drives = []
        self.arms = []
        self.frames = 0

    def grab_frame(self, cam, path):
        self.frames += 1
        with open(path, "wb") as f:
            f.write(b"\xff\xd8")

    def drive(self, lin, ang):
        self.drives.append((lin, ang))

    def move_arm(self, side, joints):
        self.arms.append((side, joints))

    def status(self):
        return {"arms": [{"side": "left", "joints_deg": [0] * 6}]}


class FakePose:
    def __init__(self, people):
        self.people = people

    def infer(self, path):
        return {"people": self.people}


class FakeSpeaker:
    def __init__(self):
        self.spoken = []

    def speak_text(self, text, now=None):
        self.spoken.append(text)
        return True


class CoachLoopTest(unittest.TestCase):
    def _loop(self, people, speaker=None, trace=None, cfg=None,
              distance_hook=None):
        client = FakeClient()
        pose = FakePose(people)
        loop = coach_loop.CoachLoop(client, pose, speaker=speaker, trace=trace,
                                    cfg=cfg, distance_hook=distance_hook)
        return loop, client

    def test_no_person_triggers_scan(self):
        loop, client = self._loop([])
        perc, action, _ = loop.step()
        self.assertFalse(perc["person_found"])
        self.assertNotEqual(action["chassis"]["ang"], 0)
        self.assertEqual(len(client.drives), 1)

    def test_person_detected_moves_toward(self):
        people = [{"score": 0.9, "keypoints": kps_tpose()}]
        loop, client = self._loop(people)
        perc, action, _ = loop.step()
        self.assertTrue(perc["person_found"])
        self.assertGreater(action["chassis"]["lin"], 0)
        self.assertGreaterEqual(client.drives[0][0], 0)

    def test_tpose_ok_produces_no_hint(self):
        people = [{"score": 0.9, "keypoints": kps_tpose()}]
        loop, _ = self._loop(people)
        perc, _, metrics = loop.step()
        self.assertTrue(perc["tpose_ok"])
        self.assertIsNone(perc["hint"])

    def test_bad_tpose_produces_hint_and_speaks(self):
        people = [{"score": 0.9, "keypoints": kps_tpose(tpose=False)}]
        sp = FakeSpeaker()
        # the person is already at the standoff distance, so the loop is in
        # OBSERVE and the coaching hint is allowed to be spoken
        loop, _ = self._loop(people, speaker=sp,
                              distance_hook=lambda perc: (1.6, 3.0))
        perc, action, metrics = loop.step()
        self.assertFalse(perc["tpose_ok"])
        self.assertTrue(perc["hint"])
        self.assertTrue(any("肩" in t for t in sp.spoken), sp.spoken)

    def test_trace_records_step(self):
        events = []

        class T:
            def event(self, kind, stage=None, **kw):
                events.append((kind, stage, kw))
        people = [{"score": 0.9, "keypoints": kps_tpose()}]
        loop, _ = self._loop(people, trace=T())
        loop.step()
        self.assertTrue(any(e[0] == "coach_step" for e in events))
