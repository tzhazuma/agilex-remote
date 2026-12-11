"""规划器契约测试：假的 OpenAI 服务，检查 JSON 解析、校验与回退。"""
import json
import os
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "backend"))

import planner as P  # noqa: E402

STATE = {"content": '{"skill": "turn_angle", "args": {"angle_deg": 15}, "reason": "先转过去"}',
         "status": 200}


class FakeOpenAI(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        self.last = json.loads(raw.decode() or "{}")
        if STATE["status"] != 200:
            self.send_response(STATE["status"])
            self.end_headers()
            return
        body = json.dumps({"choices": [{"message": {"content": STATE["content"]}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class PlannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.port), FakeOpenAI)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.cfg = {"default": "fake",
                   "providers": {"fake": {"base_url": "http://127.0.0.1:%d/v1" % cls.port,
                                          "model": "fake-model", "api_key": "x"}}}

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        STATE["content"] = ("{\"skill\": \"turn_angle\", \"args\": {\"angle_deg\": 15}, "
                            "\"reason\": \"先转过去\"}")
        STATE["status"] = 200

    def test_plan_parses_a_json_reply(self):
        out = P.plan(self.cfg, {"person_found": True},
                     [{"name": "turn_angle", "description": "转",
                       "params": {"type": "object"}}])
        self.assertFalse(out.get("error"))
        self.assertEqual(out["skill"], "turn_angle")
        self.assertEqual(out["args"]["angle_deg"], 15)
        self.assertEqual(out["provider"], "fake")

    def test_fenced_json_is_accepted(self):
        STATE["content"] = "```json\n{\"skill\": null, \"args\": {}, \"reason\": \"没把握\"}\n```"
        out = P.plan(self.cfg, {}, [])
        self.assertFalse(out.get("error"))
        self.assertIsNone(out["skill"])

    def test_bad_reply_degrades_to_error_without_raising(self):
        STATE["content"] = "我不确定"
        out = P.plan(self.cfg, {}, [])
        self.assertTrue(out.get("error"))
        self.assertIsNone(out["skill"])

    def test_http_error_is_reported(self):
        STATE["status"] = 500
        out = P.plan(self.cfg, {}, [])
        self.assertTrue(out.get("error"))
        STATE["status"] = 200

    def test_unknown_provider_is_reported(self):
        out = P.plan(self.cfg, {}, [], provider="nope")
        self.assertTrue(out.get("error"))

    def test_messages_carry_the_catalog(self):
        msgs = P.build_messages({"person_found": False},
                                [{"name": "turn_angle", "description": "转一下"}], None)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("turn_angle", msgs[1]["content"])

    def test_parse_plan_rejects_bad_shapes(self):
        with self.assertRaises(P.PlannerError):
            P.parse_plan('{"skill": 3, "args": {}}')
        with self.assertRaises(P.PlannerError):
            P.parse_plan('{"skill": "x", "args": 5}')


if __name__ == "__main__":
    unittest.main()
