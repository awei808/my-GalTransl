"""回归测试：缓存目录树 is_metadata 判断。

pass0/1/2_cache 是元数据（GlobalPrompt / *.meta.json / *.batch.json），
pass3_cache 是翻译缓存（*.txt.json），不应标记为元数据。
"""

import os
import tempfile
import unittest

from GalTransl.server import _build_cache_tree, _collect_cache_files


class CacheTreeIsMetadataTests(unittest.TestCase):
    """回归：pass3_cache 文件不再被误标为元数据（修复 441-444 行的目录列表）"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        for d in ("pass0_cache", "pass1_cache", "pass2_cache", "pass3_cache"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str) -> str:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("[]")
        return path

    def _find_file(self, nodes: list, rel: str):
        for n in nodes:
            if n.get("path") == rel:
                return n
            for c in n.get("children", []):
                r = self._find_file([c], rel)
                if r:
                    return r
        return None

    def test_pass3_file_is_not_metadata(self) -> None:
        """pass3_cache 翻译缓存不应标记为元数据（本次修复的回归锚点）"""
        self._write("pass3_cache/00_02.txt.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "pass3_cache/00_02.txt.json")
        self.assertIsNotNone(n, "pass3 文件节点未找到")
        self.assertFalse(n["is_metadata"])

    def test_pass0_file_is_metadata(self) -> None:
        """pass0_cache 全局提示词是元数据"""
        self._write("pass0_cache/GlobalPrompt.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "pass0_cache/GlobalPrompt.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])

    def test_pass1_file_is_metadata(self) -> None:
        """pass1_cache 文件级元数据"""
        self._write("pass1_cache/00_02.meta.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "pass1_cache/00_02.meta.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])

    def test_pass2_file_is_metadata(self) -> None:
        """pass2_cache 批次级元数据"""
        self._write("pass2_cache/00_02.batch.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "pass2_cache/00_02.batch.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])

    def test_root_file_is_not_metadata(self) -> None:
        """缓存根目录下普通文件不是元数据"""
        self._write("config.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "config.json")
        self.assertIsNotNone(n)
        self.assertFalse(n["is_metadata"])

    def test_gendic_cache_file_is_metadata(self) -> None:
        """gendic_cache 断点分片是元数据（不作为翻译缓存呈现/解析）"""
        self._write("gendic_cache/terms-b0.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "gendic_cache/terms-b0.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])

    def test_fix_report_file_is_metadata(self) -> None:
        """fix_report 修复报告是程序产物（元数据口径），不作为翻译缓存呈现"""
        self._write("fix_report/latest.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "fix_report/latest.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])

    def test_fix_report_subdir_file_is_metadata(self) -> None:
        """fix_report 子目录内文件同样按目录前缀标记（口径与 gendic_cache 一致）"""
        self._write("fix_report/sub/latest.json")
        nodes = _build_cache_tree(self.root)
        n = self._find_file(nodes, "fix_report/sub/latest.json")
        self.assertIsNotNone(n)
        self.assertTrue(n["is_metadata"])


class CollectCacheFilesMetadataExclusionTests(unittest.TestCase):
    """回归：_collect_cache_files 跳过元数据（含 route_analysis 路线分析分片）"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        for d in ("pass0_cache/route_analysis", "pass1_cache", "pass2_cache", "pass3_cache"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str) -> None:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("{}" if "route_analysis" in rel else "[]")

    def test_route_analysis_shards_excluded(self) -> None:
        """路线分析分片不参与构建枚举，否则按翻译缓存解析必报错"""
        self._write("pass0_cache/route_analysis/共通线.json")
        self._write("pass0_cache/GlobalPrompt.json")
        self._write("pass0_cache/PlotRouteMap.json")
        files = _collect_cache_files(self.root)
        self.assertEqual(files, [])

    def test_pass3_files_still_collected(self) -> None:
        """排除分片不得误伤 pass3 翻译缓存的枚举"""
        self._write("pass0_cache/route_analysis/线A.json")
        self._write("pass3_cache/00_01.txt.json")
        files = _collect_cache_files(self.root)
        self.assertEqual(files, ["pass3_cache/00_01.txt.json"])

    def test_gendic_shards_excluded(self) -> None:
        """GenDic 断点续跑分片不参与构建枚举（dict 形状，按翻译缓存解析必报错）"""
        self._write("gendic_cache/terms-b0.json")
        self._write("gendic_cache/llm-b1.json")
        files = _collect_cache_files(self.root)
        self.assertEqual(files, [])

    def test_gendic_shards_not_ignored_at_cache_root(self) -> None:
        """排除仅限 gendic_cache 子目录，缓存根目录同名文件不受影响（防误伤）"""
        self._write("gendic_cache/terms-b0.json")
        self._write("00_01.txt.json")
        files = _collect_cache_files(self.root)
        self.assertEqual(files, ["00_01.txt.json"])


if __name__ == "__main__":
    unittest.main()
