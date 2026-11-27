"""part2 路由委托「是否已处理」返回值测试。

背景：`route_project_api` 末尾把剩余路由委托给 `route_project_api_part2`，
旧实现无返回值、调用方无条件补一发 404 —— 凡 part2 处理的路径都会在正确
响应体之后再写一段 404（HTTP/1.0 + Content-Length 定界下未暴露，启用
keep-alive 后会被当成下一个请求的响应）。

修复：part2 返回「是否已处理」布尔值（命中任意分支即 True，含 405/4xx/5xx
与 SSE 等已发送的错误/流式响应），调用方仅在 False 时发 404 兜底。

两层断言：
- 单元层：以最小 handler 替身直调 `route_project_api_part2`，覆盖全部 18 个
  分支的返回值（True + 恰好一次响应）、方法不匹配 405、异常路径、未命中 False；
- 端到端层：raw socket 读完整连接流，断言整条流**只有一个状态行**
  （委托前漏标 return True 的分支会在此处暴露出第二段 404）。
"""
import importlib
import json
import os
import socket
import tempfile
import threading
import unittest
from http import HTTPStatus

from GalTransl import AppSettings
from GalTransl import server as _server_mod
from GalTransl import server_backend
from GalTransl.server_handlers_project2 import route_project_api_part2
from GalTransl.server_runtime import encode_project_dir

_ORIGINAL_SETTINGS_PATH = AppSettings._SETTINGS_PATH
_ORIGINAL_PROFILES_PATH = server_backend._BACKEND_PROFILES_PATH

# part2 全部 18 个精确匹配分支（method, sub_path）
PART2_MATCHED_CASES = [
    ("GET", "/progress"), ("GET", "/runtime"), ("POST", "/runtime/notices/clear"),
    ("POST", "/stop"), ("GET", "/dictionary"), ("GET", "/dictionary/project"),
    ("POST", "/dictionary/project/create"), ("POST", "/dictionary/project/save"),
    ("POST", "/dictionary/project/delete"), ("GET", "/name-table"),
    ("POST", "/name-table/generate"), ("POST", "/name-table/ai-translate"),
    ("POST", "/name-table/save"), ("GET", "/name-dict"), ("GET", "/problems"),
    ("GET", "/alt-translations"), ("GET", "/fix-report"), ("GET", "/logs"),
]


class _FakeHandler:
    """route_project_api_part2 的最小 handler 替身：只记录响应，不走网络。"""

    def __init__(self, command: str = "GET", path: str = "/",
                 fail_json_body: bool = False) -> None:
        self.command = command
        self.path = path
        self._fail_json_body = fail_json_body
        self.sent = []

    def _send_json(self, payload, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.sent.append((int(status), payload))

    def _read_json_body(self) -> dict:
        if self._fail_json_body:
            raise json.JSONDecodeError("bad json", "{", 0)
        return {}


class _StubRegistry:
    """单测替身：job 查询恒空，submit 抛错模拟提交失败（不产生真实任务）。"""

    def get_project_job(self, project_dir: str):
        return None

    def request_project_stop(self, project_dir: str):
        return None

    def submit(self, spec: dict) -> dict:
        raise ValueError("stub: submit 不会成功")


class Part2HandledReturnValueTests(unittest.TestCase):
    """单元层：全部 18 分支返回 True 且恰好发送一次响应；未命中返回 False。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.project_dir = tempfile.mkdtemp()

    def _run(self, method: str, sub_path: str, handler: _FakeHandler) -> bool:
        return route_project_api_part2(handler, _StubRegistry(), self.project_dir, sub_path)

    def test_all_matched_branches_return_true_with_single_response(self) -> None:
        for method, sub in PART2_MATCHED_CASES:
            with self.subTest(method=method, sub=sub):
                handler = _FakeHandler(command=method, path=sub)
                handled = self._run(method, sub, handler)
                self.assertTrue(handled, f"{method} {sub} 应判定为已处理")
                self.assertEqual(
                    len(handler.sent), 1,
                    f"{method} {sub} 应恰好发送一次响应，实际 {handler.sent}",
                )
                status, _ = handler.sent[0]
                self.assertLess(status, 500, f"{method} {sub} 不应触发 500")

    def test_method_mismatch_branch_still_counts_as_handled(self) -> None:
        # POST-only 分支用 GET 访问：发送 405 也算已处理
        handler = _FakeHandler(command="GET", path="/stop")
        self.assertTrue(self._run("GET", "/stop", handler))
        self.assertEqual(handler.sent[0][0], HTTPStatus.METHOD_NOT_ALLOWED)

    def test_exception_path_counts_as_handled(self) -> None:
        # JSON body 解析异常已发送 400 错误响应 → 同样算已处理
        handler = _FakeHandler(command="POST", path="/dictionary/project/save",
                               fail_json_body=True)
        self.assertTrue(self._run("POST", "/dictionary/project/save", handler))
        self.assertEqual(handler.sent[0][0], HTTPStatus.BAD_REQUEST)

    def test_unmatched_path_returns_false_without_sending(self) -> None:
        handler = _FakeHandler(command="GET", path="/definitely-not-part2")
        handled = self._run("GET", "/definitely-not-part2", handler)
        self.assertFalse(handled, "未命中任何分支应返回 False（404 由调用方兜底）")
        self.assertEqual(handler.sent, [], "未命中路径不应在 part2 内发送任何响应")


def _start_server(workspace_root: str):
    # 与 test_server_routes_smoke 相同的全局配置钉目录：避免 PUT/读后端配置
    # 落到真实程序目录（本文件虽只发项目级请求，仍按同口径隔离）
    AppSettings._SETTINGS_PATH = os.path.join(workspace_root, "app_settings.json")
    server_backend._BACKEND_PROFILES_PATH = os.path.join(workspace_root, "backend_profiles.yaml")
    os.environ["GALTRANSL_WORKSPACE_ROOT"] = workspace_root
    os.environ.pop("GALTRANSL_API_TOKEN", None)
    importlib.reload(_server_mod)
    registry = _server_mod.JobRegistry()
    srv = _server_mod.ThreadingHTTPServer(
        ("127.0.0.1", 0), _server_mod.build_handler(registry)
    )
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


class Part2SingleStatusLineEndToEndTests(unittest.TestCase):
    """端到端：part2 各分支与未命中路径的完整连接流只能有一个 HTTP 状态行。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(setattr, AppSettings, "_SETTINGS_PATH", _ORIGINAL_SETTINGS_PATH)
        cls.addClassCleanup(
            setattr, server_backend, "_BACKEND_PROFILES_PATH", _ORIGINAL_PROFILES_PATH
        )
        cls.addClassCleanup(
            setattr, _server_mod, "_BACKEND_PROFILES_PATH", _ORIGINAL_PROFILES_PATH
        )
        cls.server, cls.port = _start_server(cls.tmp)
        cls.project_dir = os.path.join(cls.tmp, "probe_project")
        os.makedirs(os.path.join(cls.project_dir, "gt_input"), exist_ok=True)
        cls.project_id = encode_project_dir(cls.project_dir)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _raw_request(self, method: str, path: str, body: bytes = b"") -> bytes:
        """raw socket 发一整个请求并读到连接关闭，返回完整字节流。

        服务端为 HTTP/1.0（响应后关连接），故读到 EOF 即完整；
        若委托后还残留第二次响应，会原样出现在字节流里。
        """
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        try:
            lines = [f"{method} {path} HTTP/1.0", f"Host: 127.0.0.1:{self.port}"]
            if body:
                lines.append("Content-Type: application/json")
                lines.append(f"Content-Length: {len(body)}")
            payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body
            sock.sendall(payload)
            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks)
        finally:
            sock.close()

    def _assert_single_status_line(self, method: str, sub: str, body: bytes = b"") -> None:
        raw = self._raw_request(method, f"/api/projects/{self.project_id}{sub}", body)
        # 残留的第二段响应没有前置换行（紧贴前一个响应体），必须按子串计数而非按行切分
        status_line_count = raw.count(b"HTTP/1.0 ")
        self.assertEqual(
            status_line_count, 1,
            f"{method} {sub} 连接流中出现 {status_line_count} 个状态行"
            f"（委托后残留 404）：{raw[:400]!r}",
        )

    def test_get_forms_of_all_part2_routes_emit_single_response(self) -> None:
        # GET 分支本体 + POST 分支的 GET 形态（命中分支发送 405，也算已处理）
        for _method, sub in PART2_MATCHED_CASES:
            with self.subTest(method="GET", sub=sub):
                self._assert_single_status_line("GET", sub)

    def test_post_part2_routes_emit_single_response(self) -> None:
        for method, sub in PART2_MATCHED_CASES:
            if method != "POST":
                continue
            # /name-table/generate 的 POST 会 submit 真实 dump-name 后台任务线程
            # （probe 项目无 config.yaml，任务注定失败但线程可能跨测试类存活）；
            # 单状态线断言已由其 GET 形态（405，无副作用）覆盖，此处跳过
            if sub == "/name-table/generate":
                continue
            with self.subTest(method=method, sub=sub):
                self._assert_single_status_line("POST", sub, b"{}")

    def test_unmatched_project_route_returns_single_404(self) -> None:
        raw = self._raw_request("GET", f"/api/projects/{self.project_id}/nope-nope")
        self.assertEqual(raw.count(b"HTTP/1.0 "), 1, f"应只有一个状态行：{raw[:400]!r}")
        first_line = raw.split(b"\r\n", 1)[0]
        self.assertTrue(first_line.startswith(b"HTTP/1.0 404"), first_line)


if __name__ == "__main__":
    unittest.main()
