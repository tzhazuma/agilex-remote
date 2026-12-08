#!/usr/bin/env python3
"""Offline tests for tools/export_lerobot.py, tools/replay_shadow.py and the
read-only voice skills.

No robot, no network.  Run:
    python -m unittest tests.test_export_replay -v
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


E = _load("export_lerobot", "tools/export_lerobot.py")
R = _load("replay_shadow", "tools/replay_shadow.py")
import skills_voice as V  # noqa: E402


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class ExportLerobotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-export-")
        self.src = os.path.join(self.tmp, "runs")
        self.run = E.make_fake_run(self.src)
        self.out = os.path.join(self.tmp, "ds")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _info(self):
        with open(os.path.join(self.out, "meta", "info.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_export_layout_and_meta(self):
        summary = E.export([self.src], self.out)
        self.assertTrue(summary["ok"], summary)
        self.assertEqual(summary["episodes"], 1)
        self.assertEqual(summary["cameras"], ["cam2"])

        info = self._info()
        self.assertIn(info["format"], (E.FORMAT_V3, E.FORMAT_V2_JSONL))
        self.assertEqual(info["fps"], 10)
        self.assertEqual(info["action_space"], "joint_position_deg")
        self.assertEqual(info["total_episodes"], 1)
        self.assertGreater(info["total_frames"], 0)
        for key in ("observation.state", "action", "action_space",
                    "action_source", "observation.images.cam2"):
            self.assertIn(key, info["features"])
        self.assertEqual(info["features"]["observation.state"]["shape"], [12])
        self.assertEqual(info["features"]["action"]["shape"], [6])
        self.assertEqual(info["features"]["observation.images.cam2"]["info"]["encoding"],
                         "png_frames")

        ext = "parquet" if info["format"] == E.FORMAT_V3 else "jsonl"
        data_path = os.path.join(self.out, "data", "chunk-000", "episode_000000." + ext)
        self.assertTrue(os.path.isfile(data_path))

        eps = read_jsonl(os.path.join(self.out, "meta", "episodes.jsonl"))
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps[0]["run_id"], os.path.basename(self.run))
        self.assertEqual(eps[0]["action_source"], "shadow_plan")
        self.assertEqual(eps[0]["image_cameras"], ["cam2"])
        self.assertEqual(eps[0]["length"], 5)  # guard, point, hold*2, return

        video_dir = os.path.join(self.out, "videos", "chunk-000",
                                 "observation.images.cam2", "episode_000000")
        self.assertTrue(os.path.isdir(video_dir))
        self.assertEqual(len(os.listdir(video_dir)), 1)

    def test_export_rows_carry_state_action_and_source(self):
        E.export([self.src], self.out)
        info = self._info()
        ext = "parquet" if info["format"] == E.FORMAT_V3 else "jsonl"
        data_path = os.path.join(self.out, "data", "chunk-000", "episode_000000." + ext)
        if ext == "jsonl":
            rows = read_jsonl(data_path)
        else:
            import pyarrow.parquet as pq  # noqa: F401
            rows = pq.read_table(data_path).to_pylist()
        self.assertEqual(len(rows), 5)
        home = [0.0, 0.0, -6.0, -89.0, 12.0, 10.0]
        point = [3.0, 1.5, -9.0, -84.0, 9.0, 12.0]
        self.assertEqual(rows[0]["observation.state"][:6], home)
        self.assertEqual(rows[-1]["observation.state"][:6], point)
        self.assertEqual(rows[0]["action"], home)
        self.assertEqual(rows[-2]["action"], point)
        self.assertEqual(rows[-1]["action"], home)
        for row in rows:
            self.assertEqual(row["action_space"], "joint_position_deg")
            self.assertEqual(row["action_source"], "shadow_plan")
            self.assertEqual(row["frame_index"], rows.index(row))
            self.assertIsNotNone(row["observation.images.cam2"])

    def test_run_without_images_omits_the_field_and_says_so(self):
        bare = os.path.join(self.src, "bare")
        os.makedirs(bare)
        with open(os.path.join(bare, "receipt.json"), "w", encoding="utf-8") as f:
            json.dump({"run_id": "bare", "skill": "observe", "args": {},
                       "result": {"ok": True,
                                  "state_after": {"arms": {"left": {
                                      "joints_deg": [0, 0, -6, -89, 12, 10]}}}},
                       "result_ok": True}, f)
        out = os.path.join(self.tmp, "ds_bare")
        summary = E.export([bare], out)
        self.assertTrue(summary["ok"], summary)
        self.assertEqual(summary["cameras"], [])
        with open(os.path.join(out, "meta", "info.json"), encoding="utf-8") as f:
            info = json.load(f)
        self.assertFalse([k for k in info["features"]
                          if k.startswith("observation.images.")])
        self.assertTrue(any("no step_NNNN" in n for n in info["notes"]), info["notes"])
        self.assertTrue(any("no shadow trajectory" in n for n in info["notes"]),
                        info["notes"])


class ReplayShadowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="test-replay-")
        cls.kin = R.PiperKinematics(R.URDF)
        cls.straight = R._build_line_trajectory(
            cls.kin, os.path.join(cls.tmp, "straight.jsonl"))
        cls.perturbed = R._build_line_trajectory(
            cls.kin, os.path.join(cls.tmp, "perturbed.jsonl"), perturb_frac=0.5)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_straight_trajectory_diffs_near_zero(self):
        report = R.replay(self.straight)
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["within_tolerance"], report)
        self.assertLess(report["max_position_error_mm"], 1.0)
        self.assertLess(report["max_orientation_error_deg"], 1.0)
        self.assertFalse(report["motion_performed"])
        self.assertTrue(report["shadow"])

    def test_perturbed_trajectory_is_detected(self):
        good = R.replay(self.straight)
        bad = R.replay(self.perturbed)
        self.assertTrue(bad["ok"], bad)
        self.assertFalse(bad["within_tolerance"], bad)
        self.assertGreater(bad["max_position_error_mm"],
                           good["max_position_error_mm"])
        self.assertGreater(bad["max_orientation_error_deg"],
                           good["max_orientation_error_deg"])

    def test_explicit_expect_pose_wins(self):
        recs = read_jsonl(self.straight)
        # Guard's own FK pose is the identity expectation; an explicit pose
        # shifted 1 cm must surface as ~10 mm error on that record only.
        kin = self.kin
        import math
        q = [math.radians(v) for v in recs[0]["joints_deg"]]
        t = kin.fk(q)
        shifted = (t[:3, 3] + [0.01, 0.0, 0.0]).tolist()
        recs[0]["expect_pose"] = {"position": shifted,
                                  "rotation_matrix": t[:3, :3].tolist()}
        path = os.path.join(self.tmp, "explicit.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
        report = R.replay(path)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["steps"][0]["expected_source"], "explicit")
        self.assertAlmostEqual(report["steps"][0]["position_error_mm"], 10.0,
                               delta=0.5)

    def test_shadow_flag_is_honoured_and_never_moves(self):
        report = R.replay(self.straight)
        self.assertTrue(report["shadow"])
        self.assertFalse(report["motion_performed"])
        self.assertIn("zero-motion", report["note"])


class VoiceSkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-voice-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_three_names_registered_read_only(self):
        for name in ("speak", "listen", "stop_gate"):
            self.assertIn(name, V.READ_ONLY)
        self.assertEqual(V.MOTION, {})

    def test_speak_without_voice_package_is_not_fatal(self):
        out = V.skill_speak(self.tmp, {"text": "请抬手"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "voice not configured")
        self.assertEqual(out["text"], "请抬手")
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "speak.json")))

    def test_speak_rejects_stop_gate_keywords(self):
        out = V.skill_speak(self.tmp, {"text": "停"})
        self.assertFalse(out["ok"])
        self.assertIn("stop-gate", out["error"])

    def test_listen_without_voice_package_is_not_fatal(self):
        out = V.skill_listen(self.tmp, {"timeout_s": 1})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "voice not configured")
        self.assertEqual(out["timeout_s"], 1.0)

    def test_stop_gate_refuses_and_does_not_execute(self):
        out = V.skill_stop_gate(self.tmp, {})
        self.assertFalse(out["ok"])
        self.assertTrue(out["bypass"])
        self.assertFalse(out["executed"])
        self.assertIn("kws_gate", out["path"])


if __name__ == "__main__":
    unittest.main()
