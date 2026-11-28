"""端点级测试：POST /api/projects/:id/reveal 的 is_metadata 路径解析。

背景：缓存树的元数据节点（pass1_cache / gendic_cache / aftertrans_cache / fix_report）
路径相对 cache_root 且含子目录；裸名元数据文件（旧版平铺布局）位于 gt_input。
元数据分支此前拒绝一切含路径分隔符的路径（一律 400），导致树内所有 is_metadata=true
节点的「在文件管理器中打开」不可用；现改为：含分隔符 → 解析到 cache_dir，
裸名 → 解析到 gt_input（兼容语义不变）。
"""

import importlib
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

import orjson

from GalTransl import server as _server_mod
from GalTransl import server_handlers_project as _handlers


def _start_server(workspace_root: str) -> tuple:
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


class RevealEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp()
        cls.server, cls.port = _start_server(cls.tmp)
        _, init = cls._req("POST", "/api/projects/init", body={"name": f"reveal_{os.urandom(4).hex()}"})
        cls.project_id = init["project_id"]
        cls.project_dir = init["project_dir"]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    @classmethod
    def _req(cls, method: str, path: str, body=None):
        url = f"http://127.0.0.1:{cls.port}{path}"
        data = orjson.dumps(body) if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, orjson.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            return exc.code, orjson.loads(exc.read().decode() or "{}")

    @classmethod
    def _write(cls, rel: str) -> None:
        path = os.path.join(cls.project_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{}")

    def _reveal(self, path: str, is_metadata: bool):
        return self._req(
            "POST",
            f"/api/projects/{self.project_id}/reveal",
            body={"path": path, "is_metadata": is_metadata},
        )

    def test_nested_metadata_resolves_under_cache_dir(self) -> None:
        """树内嵌套元数据节点（fix_report / pass1_cache）解析到 cache_dir 而非 400"""
        self._write(os.path.join("transl_cache", "fix_report", "latest.json"))
        self._write(os.path.join("transl_cache", "pass1_cache", "a.txt.json.meta.json"))
        with patch.object(_handlers, "_open_in_file_manager") as opener:
            for rel in ("fix_report/latest.json", "pass1_cache/a.txt.json.meta.json"):
                status, body = self._reveal(rel, is_metadata=True)
                self.assertEqual(status, 200, f"{rel}: {body}")
                self.assertTrue(body["success"])
                self.assertEqual(
                    os.path.normcase(os.path.abspath(body["path"])),
                    os.path.normcase(os.path.abspath(os.path.join(self.project_dir, "transl_cache", *rel.split("/")))),
                )
                self.assertTrue(opener.called)

    def test_bare_metadata_name_resolves_under_gt_input(self) -> None:
        """裸名元数据文件保持旧语义：解析到 gt_input"""
        self._write(os.path.join("gt_input", "FileMetaData.json"))
        with patch.object(_handlers, "_open_in_file_manager") as opener:
            status, body = self._reveal("FileMetaData.json", is_metadata=True)
            self.assertEqual(status, 200, body)
            self.assertEqual(
                os.path.normcase(os.path.abspath(body["path"])),
                os.path.normcase(os.path.abspath(os.path.join(self.project_dir, "gt_input", "FileMetaData.json"))),
            )
            self.assertTrue(opener.called)

    def test_missing_metadata_path_returns_404(self) -> None:
        """元数据路径不存在时返回 404（裸名 gt_input 分支语义不变）"""
        status, body = self._reveal("not_exist.json", is_metadata=True)
        self.assertEqual(status, 404, body)
        status, _ = self._reveal("pass1_cache/missing.meta.json", is_metadata=True)
        self.assertEqual(status, 404)

    def test_traversal_rejected(self) -> None:
        """目录穿越拒绝（400），两个分支均不放松"""
        with patch.object(_handlers, "_open_in_file_manager"):
            status, body = self._reveal("../escape.json", is_metadata=True)
            self.assertEqual(status, 400, body)
            # normpath 可折叠单层 ..（塌缩成裸名走 gt_input 分支，不越界），双层 .. 仍被拒绝
            status, _ = self._reveal("pass1_cache/../../escape.json", is_metadata=True)
            self.assertEqual(status, 400)

    def test_non_metadata_nested_path_unchanged(self) -> None:
        """非元数据分支不受本次改动影响：嵌套路径仍解析到 cache_dir"""
        self._write(os.path.join("transl_cache", "pass3_cache", "b.txt.json"))
        with patch.object(_handlers, "_open_in_file_manager") as opener:
            status, body = self._reveal("pass3_cache/b.txt.json", is_metadata=False)
            self.assertEqual(status, 200, body)
            self.assertTrue(body["path"].replace("\\", "/").endswith("transl_cache/pass3_cache/b.txt.json"))
            self.assertTrue(opener.called)


if __name__ == "__main__":
    unittest.main()
