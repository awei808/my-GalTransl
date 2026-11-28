# -*- coding: utf-8 -*-
"""文件级/批次级元数据键口径解析测试。

覆盖：
  - metadata_key_candidates 候选序列：原样 → 剥 _N 分批后缀 → 还原 -} 后的 basename
  - ForGalJsonTranslate._resolve_batch_metadata：子目录扁平化键直接命中（新口径）、
    旧缓存 basename 键回退命中、分批后缀 + 旧键组合
  - ForGalJsonTranslate._resolve_file_metadata：旧缓存 basename 键回退命中
  - ForBatchMetaData._build_file_metadata_block：旧缓存 basename 键回退命中

使用 __new__ 打桩，不触发真实 __init__（无令牌池/网络）。
"""

import unittest

from GalTransl.Backend.ForBatchMetaData import ForBatchMetaData
from GalTransl.Backend.ForGalJsonTranslate import ForGalJsonTranslate
from GalTransl.Backend.metadata import BatchMetadata, FileMetaData
from GalTransl.Backend.utils import metadata_key_candidates


def _bm(file_id: str) -> BatchMetadata:
    return BatchMetadata(
        id=file_id,
        batches=[{"区间": [1, 5], "视角": "主视角", "h": 0.0, "用词色彩": "平实"}],
    )


def _fm() -> FileMetaData:
    return FileMetaData(character=["主角"], plot="剧情梗概")


def _translator(**attrs) -> ForGalJsonTranslate:
    """打桩文件级/批次级元数据解析所需的最小属性（惰性载入标记为已载入）。"""
    t = ForGalJsonTranslate.__new__(ForGalJsonTranslate)
    t.batch_metadata_map = {}
    t._batch_metadata_by_file = {}
    t._batch_metadata_loaded = True
    t.file_metadata_map = {}
    t._file_metadata_by_file = {}
    t._file_metadata_loaded = True
    for k, v in attrs.items():
        setattr(t, k, v)
    return t


class MetadataKeyCandidatesTests(unittest.TestCase):
    def test_plain_name_single_candidate(self) -> None:
        self.assertEqual(metadata_key_candidates("f.json"), ["f.json"])

    def test_chunk_suffix_yields_stripped_candidate(self) -> None:
        self.assertEqual(
            metadata_key_candidates("f.json_0"), ["f.json_0", "f.json"]
        )

    def test_flattened_subdir_yields_basename_fallback(self) -> None:
        # 新扁平化键优先，旧 basename 键回退（还原 -} 分隔符后取 basename）
        self.assertEqual(
            metadata_key_candidates("sub-}f.json"), ["sub-}f.json", "f.json"]
        )

    def test_flattened_subdir_with_chunk_suffix(self) -> None:
        self.assertEqual(
            metadata_key_candidates("sub-}f.json_2"),
            ["sub-}f.json_2", "sub-}f.json", "f.json"],
        )

    def test_real_path_input_yields_basename(self) -> None:
        # 查询名本身带真实分隔符时同样回退 basename（与 BaseDetectRound 口径一致）
        candidates = metadata_key_candidates("sub/f.json")
        self.assertEqual(candidates, ["sub/f.json", "f.json"])

    def test_empty_name_yields_no_candidates(self) -> None:
        self.assertEqual(metadata_key_candidates(""), [])

    def test_no_duplicate_candidates(self) -> None:
        # 根级文件 basename 与原样/剥后缀名相同：候选去重，只尝试一次
        self.assertEqual(
            metadata_key_candidates("a.json"), ["a.json"]
        )


class ResolveBatchMetadataTests(unittest.TestCase):
    def test_new_flattened_key_hit_directly(self) -> None:
        # 新口径：写入侧存扁平化名 id，读取侧按扁平化名直接命中
        t = _translator(_batch_metadata_by_file={"sub-}f.json": _bm("sub-}f.json")})
        self.assertIs(t._resolve_batch_metadata("sub-}f.json").id, "sub-}f.json")

    def test_old_basename_cache_fallback_hit(self) -> None:
        # 旧缓存：pass2 产物 id 为 basename，子目录扁平化名查询经候选回退命中
        t = _translator(_batch_metadata_by_file={"f.json": _bm("f.json")})
        self.assertIs(t._resolve_batch_metadata("sub-}f.json").id, "f.json")

    def test_chunk_suffix_over_old_basename_cache(self) -> None:
        # 分片查询（sub-}f.json_2）→ 剥后缀 → 旧 basename 键逐级回退命中
        t = _translator(_batch_metadata_by_file={"f.json": _bm("f.json")})
        self.assertIs(t._resolve_batch_metadata("sub-}f.json_2").id, "f.json")

    def test_new_key_takes_priority_over_old_key(self) -> None:
        # 新旧键并存（混合态）：新扁平化键优先，不被旧 basename 条目遮蔽
        t = _translator(
            _batch_metadata_by_file={
                "f.json": _bm("f.json"),
                "sub-}f.json": _bm("sub-}f.json"),
            }
        )
        self.assertIs(t._resolve_batch_metadata("sub-}f.json").id, "sub-}f.json")

    def test_explicit_injection_beats_loaded_map(self) -> None:
        t = _translator(
            batch_metadata_map={"sub-}f.json": _bm("explicit")},
            _batch_metadata_by_file={"f.json": _bm("f.json")},
        )
        self.assertIs(t._resolve_batch_metadata("sub-}f.json").id, "explicit")

    def test_miss_returns_none(self) -> None:
        t = _translator(_batch_metadata_by_file={"other.json": _bm("other.json")})
        self.assertIsNone(t._resolve_batch_metadata("sub-}f.json"))


class ResolveFileMetadataTests(unittest.TestCase):
    def test_old_basename_cache_fallback_hit(self) -> None:
        # pass1 同类问题：旧产物按 basename 存 id，扁平化名查询回退命中
        t = _translator(_file_metadata_by_file={"f.json": _fm()})
        self.assertIs(t._resolve_file_metadata("sub-}f.json"), t._file_metadata_by_file["f.json"])

    def test_chunk_suffix_over_old_basename_cache(self) -> None:
        t = _translator(_file_metadata_by_file={"f.json": _fm()})
        self.assertIs(
            t._resolve_file_metadata("sub-}f.json_1"), t._file_metadata_by_file["f.json"]
        )

    def test_new_flattened_key_hit_directly(self) -> None:
        md = _fm()
        t = _translator(_file_metadata_by_file={"sub-}f.json": md})
        self.assertIs(t._resolve_file_metadata("sub-}f.json"), md)

    def test_explicit_chunk_suffixed_key_still_wins(self) -> None:
        # 显式注入按剥后缀匹配的原口径不变
        md = _fm()
        t = _translator(file_metadata_map={"f.json_0": md})
        self.assertIs(t._resolve_file_metadata("f.json_0"), md)


class ForBatchMetaDataFileMetaBlockTests(unittest.TestCase):
    def _engine(self, fm_map: dict) -> ForBatchMetaData:
        obj = ForBatchMetaData.__new__(ForBatchMetaData)
        obj._file_metadata_by_file = fm_map
        obj._file_metadata_loaded = True
        return obj

    def test_old_basename_cache_fallback_hit(self) -> None:
        # 批次划分阶段以扁平化名取文件级元数据：旧 pass1 产物 basename 键回退命中
        obj = self._engine({"f.json": _fm()})
        block = obj._build_file_metadata_block("sub-}f.json")
        self.assertIn("<plot_metadata>", block)
        self.assertIn("剧情梗概", block)

    def test_new_flattened_key_hit_directly(self) -> None:
        obj = self._engine({"sub-}f.json": _fm()})
        self.assertIn("剧情梗概", obj._build_file_metadata_block("sub-}f.json"))

    def test_miss_returns_empty_block(self) -> None:
        obj = self._engine({"other.json": _fm()})
        self.assertEqual(obj._build_file_metadata_block("sub-}f.json"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
