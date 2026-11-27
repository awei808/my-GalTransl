"""PUT /api/app-settings 非法载荷应返回 400 而非 500。

载荷值非法（如 maxConcurrentJobs="abc"）与非对象 JSON 体（如 []）此前落进
兜底 except Exception 返回 500；现按 400「invalid settings payload」归类，
JSON 解析错误仍归 400「invalid json body」，落盘 OSError 才是 500。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request

from GalTransl import server as _server_mod


class AppSettingsPutBadRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        registry = _server_mod.JobRegistry()
        cls.server = _server_mod.ThreadingHTTPServer(
            ("127.0.0.1", 0), _server_mod.build_handler(registry)
        )
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _put_raw(self, raw: bytes | None) -> tuple[int, dict]:
        """发 PUT 请求；raw 为 None 时发空体。返回 (状态码, 响应体 dict)。"""
        url = f"http://127.0.0.1:{self.port}/api/app-settings"
        req = urllib.request.Request(url, data=raw, method="PUT")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(body)
            except json.JSONDecodeError:
                return exc.code, {"raw": body}

    def test_bad_value_type_returns_400(self) -> None:
        status, payload = self._put_raw(
            json.dumps({"maxConcurrentJobs": "abc"}).encode("utf-8")
        )
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid settings payload"),
            f"实际响应：{payload}",
        )

    def test_non_object_body_returns_400(self) -> None:
        status, payload = self._put_raw(json.dumps([]).encode("utf-8"))
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid settings payload"),
            f"实际响应：{payload}",
        )

    def test_malformed_json_returns_400_json_message(self) -> None:
        status, payload = self._put_raw(b"{bad json")
        self.assertEqual(status, 400)
        self.assertEqual(payload.get("error"), "invalid json body")

    def test_valid_body_still_200(self) -> None:
        status, payload = self._put_raw(json.dumps({}).encode("utf-8"))
        self.assertEqual(status, 200)
        self.assertIn("maxConcurrentJobs", payload)


if __name__ == "__main__":
    unittest.main()
