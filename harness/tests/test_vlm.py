import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import skills_vlm as SV
import backend.model_server as MS

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GOOD_BOARD = {"present": True, "bbox": [0.05, 0.10, 0.35, 0.50],
              "bearing": "left", "confidence": 0.8}
GOOD_SCENE = {"summary": "工作台上有一块板件", "bbox": [0.30, 0.30, 0.52, 0.62],
              "bearing": "center", "confidence": 0.6}

STATE = {"status": 200, "obj": None, "raw": None, "delay": 0.0}


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        time.sleep(STATE["delay"])
        if STATE["raw"] is not None:
            body = STATE["raw"].encode()
        else:
            body = json.dumps(STATE["obj"], ensure_ascii=False).encode()
        self._send(STATE["status"], body)

    def do_GET(self):
        body = json.dumps({"ok": True, "model": "fake-vlm", "mode": "stub",
                           "simulated": True}).encode()
        self._send(200, body)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class VlmTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.port = cls.srv.server_address[1]
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        STATE.update(status=200, obj=GOOD_BOARD, raw=None, delay=0.0)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, "run")

        self._saved = (SV.MODELS_PATH, SV.get_frame, SV.INFER_TIMEOUT_S)
        self.addCleanup(self._restore)
        SV.MODELS_PATH = self.write_models({"fake": "http://127.0.0.1:%d" % self.port})
        SV.get_frame = lambda cam: JPEG
        SV.INFER_TIMEOUT_S = 1.0

    def _restore(self):
        SV.MODELS_PATH, SV.get_frame, SV.INFER_TIMEOUT_S = self._saved

    def write_models(self, backends, default="fake"):
        path = os.path.join(self.dir, "models.json")
        cfg = {"default": default,
               "backends": {k: {"url": v, "model": k + "-model"}
                            for k, v in backends.items()}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        return path

    def query(self, task="board_visible", cam=4, backend=None):
        args = {"cam": cam, "task": task}
        if backend is not None:
            args["backend"] = backend
        return SV.skill_vlm_query(self.out, args)


class TestVlmQuery(VlmTestBase):
    def test_valid_result_ok_and_saved(self):
        r = self.query()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["task"], "board_visible")
        self.assertEqual(r["cam"], 4)
        self.assertEqual(r["result"], GOOD_BOARD)
        self.assertFalse(r["simulated"])
        self.assertTrue(r["advisory_only"])
        self.assertFalse(r["clearance_proof"])
        self.assertIsInstance(r["latency_ms"], int)
        self.assertTrue(os.path.exists(os.path.join(self.out, "vlm_cam4.jpg")))
        self.assertTrue(os.path.exists(
            os.path.join(self.out, "vlm_board_visible_cam4_raw.txt")))

    def test_missing_key_rejected(self):
        obj = dict(GOOD_BOARD)
        obj.pop("present")
        STATE["obj"] = obj
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("missing keys", r["error"])
        self.assertIn("present", r["error"])

    def test_extra_key_rejected(self):
        obj = dict(GOOD_BOARD, distance=1.0)
        STATE["obj"] = obj
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("unexpected keys", r["error"])
        self.assertIn("distance", r["error"])

    def test_bbox_out_of_range_rejected(self):
        STATE["obj"] = dict(GOOD_BOARD, bbox=[0.9, 0.1, 0.95, 2.0])
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("bbox out of range", r["error"])

    def test_bbox_wrong_length_rejected(self):
        STATE["obj"] = dict(GOOD_BOARD, bbox=[0.1, 0.2, 0.3])
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("4-element", r["error"])

    def test_bearing_mismatch_rejected(self):
        # bbox centre is 0.20 -> left, but the answer says right
        STATE["obj"] = dict(GOOD_BOARD, bearing="right")
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("bearing mismatch", r["error"])

    def test_confidence_missing_rejected(self):
        obj = dict(GOOD_BOARD)
        obj.pop("confidence")
        STATE["obj"] = obj
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("confidence", r["error"])
        self.assertNotIn("unexpected keys", r["error"])

    def test_confidence_out_of_range_rejected(self):
        STATE["obj"] = dict(GOOD_BOARD, confidence=1.5)
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("confidence invalid", r["error"])

    def test_metric_leak_rejected(self):
        STATE["obj"] = dict(GOOD_SCENE, summary="板件距离 12 cm")
        r = self.query(task="scene_summary")
        self.assertFalse(r["ok"])
        self.assertIn("metric leak", r["error"])

    def test_metric_leak_meters_and_mm(self):
        for text in ("距离 3 米", "宽度 45mm", "约 8厘米"):
            STATE["obj"] = dict(GOOD_SCENE, summary=text)
            r = self.query(task="scene_summary")
            self.assertFalse(r["ok"], text)
            self.assertIn("metric leak", r["error"])

    def test_timeout_is_clean_failure(self):
        STATE["delay"] = 1.0
        SV.INFER_TIMEOUT_S = 0.2
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("timeout", r["error"])

    def test_http_500_is_clean_failure(self):
        STATE.update(status=500, raw='{"ok": false, "error": "boom"}')
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("HTTP 500", r["error"])
        self.assertIn("boom", r["raw"])

    def test_non_json_is_clean_failure(self):
        STATE["raw"] = "definitely not json"
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("non-JSON", r["error"])
        self.assertEqual(r["raw"], "definitely not json")

    def test_json_array_rejected(self):
        STATE["obj"] = [1, 2, 3]
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("non-object", r["error"])

    def test_bad_frame_is_clean_failure(self):
        SV.get_frame = lambda cam: b"not a jpeg"
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertIn("did not return a JPEG", r["error"])
        self.assertFalse(os.path.exists(os.path.join(self.out, "vlm_cam4.jpg")))

    def test_unknown_backend_rejected(self):
        r = self.query(backend="nope")
        self.assertFalse(r["ok"])
        self.assertIn("unknown backend", r["error"])

    def test_raw_truncated_to_300_chars(self):
        STATE["raw"] = "x" * 5000
        r = self.query()
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["raw"]), 300)


class TestVlmHealth(VlmTestBase):
    def test_partial_failure_still_ok(self):
        SV.MODELS_PATH = self.write_models({
            "up": "http://127.0.0.1:%d" % self.port,
            "down": "http://127.0.0.1:%d" % free_port(),
        })
        r = SV.skill_vlm_health(self.out, {})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["total"], 2)
        by_name = {e["name"]: e for e in r["backends"]}
        self.assertTrue(by_name["up"]["ok"])
        self.assertFalse(by_name["down"]["ok"])
        for entry in r["backends"]:
            for key in ("url", "ok", "model", "latency_ms"):
                self.assertIn(key, entry)
        self.assertEqual(by_name["up"]["model"], "fake-vlm")


class TestStubBackendRoundTrip(VlmTestBase):
    """End-to-end against the real stub server (local only, no model)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stub = MS.build_server("127.0.0.1", 0)
        cls.stub_port = cls.stub.server_address[1]
        threading.Thread(target=cls.stub.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.stub.shutdown()
        cls.stub.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        saved = {k: os.environ.pop(k) for k in ("VLM_PYTHON", "VLM_MODEL")
                 if k in os.environ}

        def restore_env():
            os.environ.update(saved)
        self.addCleanup(restore_env)
        SV.MODELS_PATH = self.write_models(
            {"robot-local": "http://127.0.0.1:%d" % self.stub_port},
            default="robot-local")

    def test_every_task_passes_validation_and_is_simulated(self):
        for task in ("board_visible", "person_present", "scene_summary"):
            r = self.query(task=task)
            self.assertTrue(r["ok"], (task, r))
            self.assertIs(r["result"]["simulated"], True)
            self.assertTrue(r["simulated"])
            self.assertFalse(r["clearance_proof"])

    def test_health_reports_stub_mode(self):
        r = SV.skill_vlm_health(self.out, {})
        self.assertTrue(r["ok"])
        self.assertEqual(r["backends"][0]["mode"], "stub")
        self.assertTrue(r["backends"][0]["simulated"])

    def test_stub_rejects_bad_request(self):
        import urllib.request
        import urllib.error
        req = urllib.request.Request(
            "http://127.0.0.1:%d/infer" % self.stub_port,
            data=json.dumps({"image_b64": "!!!not-base64!!!", "task": "board_visible",
                             "schema_version": 1}).encode(),
            method="POST", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()


if __name__ == "__main__":
    unittest.main()
