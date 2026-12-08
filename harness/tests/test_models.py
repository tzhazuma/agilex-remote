import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import skills  # noqa: E402
import skills_models as M  # noqa: E402

JPEG = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"fakejpeg"


class Backend(BaseHTTPRequestHandler):
    """Fake model hub: behaviour is controlled by class attributes."""

    responses = {}
    seen = []
    fail_health = False

    def log_message(self, *a):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.fail_health:
            return self._send(500, {"ok": False})
        return self._send(200, {"ok": True, "mode": "plugin", "kinds": ["vla", "world", "mocap"],
                                "models": {"vla": "pi05_base"}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(n).decode())
        Backend.seen.append(req)
        kind = req.get("kind")
        resp = Backend.responses.get(kind, {"ok": False, "error": "no response for %s" % kind})
        return self._send(200, resp)


class ModelsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig_models = M.MODELS
        self._orig_frame = skills.get_frame
        self._orig_save = skills._save
        skills.get_frame = lambda cam: JPEG
        skills._save = lambda d, name, data: os.path.join(d, name)
        Backend.seen = []
        Backend.fail_health = False
        Backend.responses = {}
        url = "http://127.0.0.1:%d" % self.port
        cfg = {"schema_version": 1, "backend": "t", "backends": {
            "vla": {"url": url, "kind": "vla", "model": "pi05_base"},
            "world": {"url": url, "kind": "world", "model": "fastwam"},
            "mocap": {"url": url, "kind": "mocap", "model": "gvhmr"},
            "vlm": {"url": url, "kind": "vlm", "model": "qwen"},
        }}
        path = os.path.join(self.tmp, "models.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        M.MODELS = path

    def tearDown(self):
        M.MODELS = self._orig_models
        skills.get_frame = self._orig_frame
        skills._save = self._orig_save

    def test_vla_advice_is_forced_even_if_backend_claims_usable(self):
        Backend.responses = {"vla": {"ok": True, "usable_for_motion": True,
                                     "action_shape": [1, 50, 32], "latency_ms": 600}}
        out = M.skill_vla_propose(self.tmp, {"cam": 0})
        self.assertTrue(out["ok"])
        self.assertTrue(out["advisory_only"])
        self.assertFalse(out["usable_for_motion"], "harness must override the backend claim")
        self.assertFalse(out["executable"])
        self.assertIn("normalisation", out["blocked_reason"])
        self.assertEqual(out["backend_claims"]["usable_for_motion"], True)
        self.assertGreaterEqual(out["latency_ms"], 0)

    def test_vla_wrong_kind_backend_is_refused(self):
        out = M.skill_vla_propose(self.tmp, {"cam": 0, "backend": "vlm"})
        self.assertFalse(out["ok"])
        self.assertIn("serves kind", out["error"])

    def test_world_echoes_prompt_and_stays_advisory(self):
        Backend.responses = {"world": {"ok": True, "action_shape": [32, 7],
                                       "prompt_echo": "pick up the board"}}
        out = M.skill_wm_evaluate(self.tmp, {"cam": 4, "prompt": "pick up the board"})
        self.assertTrue(out["ok"])
        self.assertFalse(out["usable_for_motion"])
        self.assertEqual(Backend.seen[-1]["payload"]["prompt"], "pick up the board")
        self.assertEqual(Backend.seen[-1]["kind"], "world")

    def test_mocap_sends_frames_and_is_advisory(self):
        Backend.responses = {"mocap": {"ok": True, "persons": [{"frames_detected": 6,
                                                                "has_smpl": True}]}}
        out = M.skill_mocap_analyze(self.tmp, {"cam": 12, "frames": 4})
        self.assertTrue(out["ok"])
        self.assertEqual(out["frames_sent"], 4)
        self.assertEqual(len(Backend.seen[-1]["payload"]["frames_b64"]), 4)
        self.assertFalse(out["usable_for_motion"])
        self.assertIn("SMPL", out["blocked_reason"])

    def test_mocap_frame_range_enforced(self):
        out = M.skill_mocap_analyze(self.tmp, {"cam": 12, "frames": 1})
        self.assertFalse(out["ok"])
        self.assertIn("2..16", out["error"])

    def test_backend_unreachable_is_clean(self):
        M.MODELS = os.path.join(self.tmp, "models.json")
        cfg = json.loads(Path(M.MODELS).read_text(encoding="utf-8"))
        cfg["backends"]["vla"]["url"] = "http://127.0.0.1:9"
        Path(M.MODELS).write_text(json.dumps(cfg), encoding="utf-8")
        out = M.skill_vla_propose(self.tmp, {"cam": 0})
        self.assertFalse(out["ok"])
        self.assertIn("unreachable", out["error"])

    def test_model_health_lists_all_and_survives_failure(self):
        out = M.skill_model_health(self.tmp, {})
        self.assertTrue(out["ok"])
        names = [b["backend"] for b in out["backends"]]
        self.assertEqual(sorted(names), ["mocap", "vla", "vlm", "world"])
        self.assertTrue(all(b["ok"] for b in out["backends"]))
        Backend.fail_health = True
        out = M.skill_model_health(self.tmp, {})
        self.assertTrue(out["ok"], "health must not fail the whole skill")
        self.assertTrue(all(not b["ok"] for b in out["backends"]))


if __name__ == "__main__":
    unittest.main()
