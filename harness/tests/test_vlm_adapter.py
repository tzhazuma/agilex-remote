"""vlm_adapter 的契约测试：输出必须能通过 harness 真实的 validate_result。

用一个假 OpenAI 兼容服务返回模型的原始文本，验证适配层把它整理成
harness 要求的形状（键集合严格相等、bbox 归一化合法、bearing 由 bbox 中心推导、
公制单位被清掉）。
"""
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import skills_vlm as SV

try:
    from backend import vlm_adapter as VA
except ImportError:                                   # 直接以文件路径加载
    import importlib.util
    import os
    _here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _spec = importlib.util.spec_from_file_location(
        "vlm_adapter", os.path.join(_here, "backend", "vlm_adapter.py"))
    VA = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(VA)

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
STATE = {"content": "", "status": 200}


class FakeOpenAI(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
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


class VlmAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vlm_port = free_port()
        cls.llm = ThreadingHTTPServer(("127.0.0.1", cls.vlm_port), FakeOpenAI)
        threading.Thread(target=cls.llm.serve_forever, daemon=True).start()
        cls.api_port = free_port()
        VA.Handler.vlm_url = "http://127.0.0.1:%d/v1" % cls.vlm_port
        VA.Handler.model = "fake-qwen3vl"
        VA.Handler.timeout = 10.0
        cls.api = ThreadingHTTPServer(("127.0.0.1", cls.api_port), VA.Handler)
        threading.Thread(target=cls.api.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.api.shutdown()
        cls.llm.shutdown()

    def infer(self, task, content):
        import base64
        import urllib.request
        STATE["content"] = content
        payload = {"image_b64": base64.b64encode(JPEG).decode(),
                   "task": task, "schema_version": 1}
        req = urllib.request.Request(
            "http://127.0.0.1:%d/infer" % self.api_port,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())

    def test_person_present_keys_and_bearing(self):
        out = self.infer("person_present",
                         '{"present": true, "bbox": [0.10, 0.20, 0.30, 0.80], '
                         '"confidence": 0.77}')
        self.assertEqual(set(out), set(SV.TASK_SCHEMAS["person_present"]))
        self.assertTrue(out["present"])
        self.assertAlmostEqual(out["bbox"][0], 0.10, places=3)
        self.assertEqual(out["bearing"], "left")          # cx=0.20 -> left
        self.assertAlmostEqual(out["confidence"], 0.77, places=3)

    def test_bearing_follows_bbox_not_model_claim(self):
        # 模型自称 left，但框在右边 -> 必须按框推导
        out = self.infer("person_present",
                         '{"present": true, "bbox": [0.70, 0.2, 0.9, 0.9], '
                         '"bearing": "left", "confidence": 0.5}')
        self.assertEqual(out["bearing"], "right")

    def test_output_passes_harness_validator(self):
        for content in ('{"present": true, "bbox": [0.2, 0.1, 0.6, 0.9], "confidence": 0.6}',
                        '{"present": false, "bbox": [0, 0, 1, 1], "confidence": 0.9}',
                        '随便一段没有 JSON 的回复',
                        '{"present": true, "bbox": [0.9, 0.9, 0.1, 0.1], "confidence": 5}'):
            out = self.infer("person_present", content)
            SV.validate_result("person_present", out)      # 不抛异常即通过

    def test_metric_leak_is_scrubbed_from_summary(self):
        out = self.infer("scene_summary",
                         '{"summary": "人距离机器人 30 厘米", "bbox": [0.4, 0.1, 0.6, 0.9], '
                         '"confidence": 0.5}')
        self.assertEqual(set(out), set(SV.TASK_SCHEMAS["scene_summary"]))
        self.assertNotIn("厘米", out["summary"])
        SV.validate_result("scene_summary", out)

    def test_unknown_task_is_refused(self):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(
            "http://127.0.0.1:%d/infer" % self.api_port,
            data=json.dumps({"image_b64": "x", "task": "nope"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_health(self):
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % self.api_port,
                                    timeout=10) as resp:
            out = json.loads(resp.read().decode())
        self.assertTrue(out["ok"])
        self.assertIn("person_present", out["tasks"])


if __name__ == "__main__":
    unittest.main()
