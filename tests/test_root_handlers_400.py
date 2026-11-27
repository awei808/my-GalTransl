"""根级 handler 错误处理缺口回归：应答码与「有无响应」锁定。

四处修复（与 PUT /api/app-settings 的 400/500 归类同型）：
1. POST /api/openai-models：timeout="abc" 等 payload 值非法 → 400（原落兜底 500）
2. PUT /api/backend-profiles/:name：非对象 JSON 体（如 []）→ 400（原 500）
3. PUT /api/projects/:id/config：非对象 JSON 体 / config 非映射值 → 400（原 500）
4. DELETE /api/backend-profiles/:name：服务端读写失败 → 500 JSON（原异常冲出
   handler，客户端收不到任何 HTTP 响应）

json.JSONDecodeError 是 ValueError 子类：坏 JSON 仍须命中第一分支回
「invalid json body」，本文件对每处都锁定该边界。
"""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from GalTransl import server as _server_mod
from GalTransl import server_backend
from GalTransl.server_runtime import encode_project_dir

# backend_profiles.yaml 未在 conftest 统一隔离（test_app_dir 断言其真实路径），
# 本文件读写该文件，setUpClass 就近 pin 到临时目录并在类结束还原。
_ORIGINAL_PROFILES_PATH = server_backend._BACKEND_PROFILES_PATH


class RootHandlersBadRequestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(
            setattr, server_backend, "_BACKEND_PROFILES_PATH", _ORIGINAL_PROFILES_PATH
        )
        server_backend._BACKEND_PROFILES_PATH = os.path.join(
            cls.tmp, "backend_profiles.yaml"
        )
        # 构造真实存在的项目目录 + config.yaml，供 PUT /config 命中写盘路径
        cls.project_dir = os.path.join(cls.tmp, "probe_project")
        os.makedirs(cls.project_dir, exist_ok=True)
        with open(os.path.join(cls.project_dir, "config.yaml"), "w", encoding="utf-8") as f:
            f.write("common: {}\n")
        cls.project_id = encode_project_dir(cls.project_dir)
        registry = _server_mod.JobRegistry()
        cls.server = _server_mod.ThreadingHTTPServer(
            ("127.0.0.1", 0), _server_mod.build_handler(registry)
        )
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        # LIFO：先注册 server_close 再注册 shutdown，确保先停循环再关监听 socket
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def _raw_req(self, method: str, path: str, raw: bytes | None) -> tuple[int, dict]:
        """发原始字节体请求；raw 为 None 时发空体。返回 (状态码, 响应体 dict)。"""
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, data=raw, method=method)
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(body)
            except json.JSONDecodeError:
                return exc.code, {"raw": body}

    # --- 1. POST /api/openai-models ---
    def test_openai_models_bad_timeout_returns_400(self) -> None:
        status, payload = self._raw_req(
            "POST", "/api/openai-models", json.dumps({"timeout": "abc"}).encode("utf-8")
        )
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid payload"),
            f"实际响应：{payload}",
        )

    def test_openai_models_null_timeout_returns_400(self) -> None:
        # float(None) 抛 TypeError，同为客户端载荷问题
        status, payload = self._raw_req(
            "POST", "/api/openai-models", json.dumps({"timeout": None}).encode("utf-8")
        )
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid payload"),
            f"实际响应：{payload}",
        )

    def test_openai_models_malformed_json_returns_400_json_message(self) -> None:
        status, payload = self._raw_req("POST", "/api/openai-models", b"{bad json")
        self.assertEqual(status, 400)
        self.assertEqual(payload.get("error"), "invalid json body")

    def test_openai_models_valid_body_not_500(self) -> None:
        # 本地秒拒端口：连接被拒 → 502（正确的上游错误处理），不得落 500/400
        status, payload = self._raw_req(
            "POST",
            "/api/openai-models",
            json.dumps({"endpoint": "http://127.0.0.1:9", "timeout": 1}).encode("utf-8"),
        )
        self.assertIn(status, (200, 502), f"实际响应：{payload}")

    # --- 2. PUT /api/backend-profiles/:name ---
    def test_put_profile_non_object_body_returns_400(self) -> None:
        status, payload = self._raw_req(
            "PUT", "/api/backend-profiles/probe-x", json.dumps([]).encode("utf-8")
        )
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid profile payload"),
            f"实际响应：{payload}",
        )

    def test_put_profile_malformed_json_returns_400_json_message(self) -> None:
        status, payload = self._raw_req(
            "PUT", "/api/backend-profiles/probe-x", b"{bad json"
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload.get("error"), "invalid json body")

    def test_put_profile_valid_body_still_200(self) -> None:
        with open(server_backend._BACKEND_PROFILES_PATH, "w", encoding="utf-8") as f:
            f.write("profiles: {}\n")
        status, payload = self._raw_req(
            "PUT",
            "/api/backend-profiles/probe-x",
            json.dumps({"profile": {"OpenAI-Compatible": {"tokens": []}}}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("success"), f"实际响应：{payload}")

    # --- 3. PUT /api/projects/:id/config ---
    def test_put_config_non_object_body_returns_400(self) -> None:
        status, payload = self._raw_req(
            "PUT", f"/api/projects/{self.project_id}/config", json.dumps([]).encode("utf-8")
        )
        self.assertEqual(status, 400)
        self.assertTrue(
            str(payload.get("error", "")).startswith("invalid config payload"),
            f"实际响应：{payload}",
        )

    def test_put_config_non_mapping_value_returns_400(self) -> None:
        # _write_yaml_file 按 yaml.safe_dump(dict) 落盘：字符串值会把 config.yaml
        # 写成标量破坏项目加载，须在写盘前 400 拒绝
        status, payload = self._raw_req(
            "PUT",
            f"/api/projects/{self.project_id}/config",
            json.dumps({"config": "not-a-mapping"}).encode("utf-8"),
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload.get("error"), "config must be an object")
        # 被拒绝的请求不得动到磁盘上的配置文件
        with open(os.path.join(self.project_dir, "config.yaml"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "common: {}\n")

    def test_put_config_malformed_json_returns_400_json_message(self) -> None:
        status, payload = self._raw_req(
            "PUT", f"/api/projects/{self.project_id}/config", b"{bad json"
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload.get("error"), "invalid json body")

    def test_put_config_valid_body_still_200(self) -> None:
        status, payload = self._raw_req(
            "PUT",
            f"/api/projects/{self.project_id}/config",
            json.dumps({"config": {"common": {"loggingLevel": "info"}}}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("success"), f"实际响应：{payload}")
        with open(os.path.join(self.project_dir, "config.yaml"), encoding="utf-8") as f:
            self.assertIn("loggingLevel", f.read())

    # --- 4. DELETE /api/backend-profiles/:name ---
    def test_delete_broken_store_returns_500_json(self) -> None:
        # YAML 文档为序列（非映射）：_read_backend_profiles 不抛但 data.get 会抛
        # AttributeError——服务端故障必须回 500 JSON 而非让异常冲出 handler
        with open(server_backend._BACKEND_PROFILES_PATH, "w", encoding="utf-8") as f:
            f.write("- one\n- two\n")
        status, payload = self._raw_req("DELETE", "/api/backend-profiles/any-name", None)
        self.assertEqual(status, 500, f"实际响应：{payload}")
        self.assertTrue(
            str(payload.get("error", "")).startswith("failed to delete profile"),
            f"实际响应：{payload}",
        )

    def test_delete_missing_profile_returns_404(self) -> None:
        with open(server_backend._BACKEND_PROFILES_PATH, "w", encoding="utf-8") as f:
            f.write("profiles: {}\n")
        status, payload = self._raw_req(
            "DELETE", "/api/backend-profiles/nonexistent", None
        )
        self.assertEqual(status, 404)
        self.assertIn("profile not found", str(payload.get("error", "")))


if __name__ == "__main__":
    unittest.main()
