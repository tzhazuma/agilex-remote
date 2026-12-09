#!/usr/bin/env python3
"""Integration: coach loop -> announcer (mouth) .

Checks the seam between the coaching brain and the voice output: the hint
produced by the T-Pose evaluator must reach the speaker exactly once, obey the
4 s gap, and never contain a forbidden word.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "s3_ar"))

import coach_loop
from voice.announcer import Announcer, AnnounceConfig, LevelPolicy


class FakeSpeaker:
    def __init__(self):
        self.spoken = []

    def say(self, text, now=None):
        # the announcer expects speaker.say(text) (voice/tts_say.Speaker API)
        self.spoken.append(text)
        return True

    def speak_text(self, text, now=None, level=1, key=None):
        self.spoken.append(text)
        return True


class FakeClient:
    def __init__(self):
        self.drives = []

    def grab_frame(self, cam, path):
        with open(path, "wb") as f:
            f.write(b"\xff\xd8")

    def drive(self, lin, ang):
        self.drives.append((lin, ang))

    def move_arm(self, side, joints):
        pass

    def status(self):
        return {"arms": [{"side": "left", "joints_deg": [0] * 6}]}


class FakePose:
    def __init__(self, people):
        self.people = people

    def infer(self, path):
        return {"people": self.people}


def kps(bent=False, bent_elbow=False):
    ly = 200 if bent else 240
    elbow = (240, 300) if bent_elbow else (200, 240)
    return {"nose": {"x": 320, "y": 120, "score": 0.9},
            "left_shoulder": {"x": 260, "y": ly, "score": 0.9},
            "right_shoulder": {"x": 380, "y": 240, "score": 0.9},
            "left_hip": {"x": 295, "y": 350, "score": 0.9},
            "right_hip": {"x": 345, "y": 350, "score": 0.9},
            "left_elbow": {"x": elbow[0], "y": elbow[1], "score": 0.9},
            "right_elbow": {"x": 440, "y": 240, "score": 0.9},
            "left_wrist": {"x": 140, "y": 240, "score": 0.9},
            "right_wrist": {"x": 500, "y": 240, "score": 0.9},
            "left_ankle": {"x": 295, "y": 460, "score": 0.9},
            "right_ankle": {"x": 345, "y": 460, "score": 0.9}}


class MouthIntegrationTest(unittest.TestCase):
    def _loop(self, bent=True):
        speaker = FakeSpeaker()
        announcer = Announcer(speaker=speaker,
                              cfg=AnnounceConfig(max_level=2, min_gap_s=4.0),
                              policy=LevelPolicy(max_level=2),
                              level=2)
        client = FakeClient()
        self.pose = FakePose([{"score": 0.9, "keypoints": kps(bent)}])
        loop = coach_loop.CoachLoop(client, self.pose, announcer=announcer,
                                   distance_hook=lambda perc: (1.6, 2.0))
        return loop, speaker

    def test_hint_is_spoken_once(self):
        loop, speaker = self._loop()
        loop.step(now=100.0)
        loop.step(now=101.0)
        self.assertEqual(len(speaker.spoken), 1, speaker.spoken)
        self.assertTrue(any("肩" in t for t in speaker.spoken))

    def test_same_hint_is_not_repeated(self):
        # the announcer de-duplicates identical sentences, so an unchanged
        # hint stays silent even after the gap has passed
        loop, speaker = self._loop()
        loop.step(now=100.0)
        loop.step(now=105.0)
        self.assertEqual(len(speaker.spoken), 1, speaker.spoken)

    def test_new_hint_after_gap_is_spoken(self):
        loop, speaker = self._loop()
        loop.step(now=100.0)
        loop.step(now=102.0)          # too soon
        # the learner corrects one side, the other side is flagged now
        loop.pose.people = [{"score": 0.9, "keypoints": kps(bent_elbow=True)}]
        loop.step(now=105.0)          # gap passed
        self.assertEqual(len(speaker.spoken), 2, speaker.spoken)

    def test_no_forbidden_words(self):
        loop, speaker = self._loop()
        loop.step(now=100.0)
        for t in speaker.spoken:
            self.assertNotIn("停", t)
            self.assertNotIn("别动", t)


if __name__ == "__main__":
    unittest.main()
