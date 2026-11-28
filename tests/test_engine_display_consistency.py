"""/api/translators 载荷校验（引擎展示元数据单源在后端）。

背景：翻译控制台后端下拉的中文短名/分组/组内顺序已收口到后端——
GalTransl/__init__.py 的 TRANSLATOR_SUPPORTED 每项补 label/group/order，
经 /api/translators（server_handlers_root._build_translators_payload）下发，
前端 engineDisplay.ts 只做派生与回退（短名回退引擎名、说明回退长描述、分组归其它）。
本测试直接校验载荷构造：新增引擎忘记补元数据、隐藏清单口径漂移时直接失败。

前端仅保留 ENGINE_HINTS 单行短说明表（未登记回退长描述，可用性不受影响），
此处一并核对它与载荷清单的覆盖关系，避免残留已下线引擎的死条目。
"""
import re
import unittest
from pathlib import Path
from typing import Any, Dict, List

from GalTransl import TRANSLATOR_SUPPORTED
from GalTransl.UtilityEngines import HIDDEN_TRANSLATORS, UTILITY_ENGINES
from GalTransl.server_handlers_root import _build_translators_payload

_VALID_GROUPS = {"translate", "analysis", "postprocess", "other"}

_ENGINE_DISPLAY_TS = (
    Path(__file__).resolve().parents[1] / "desktop" / "src" / "lib" / "engineDisplay.ts"
)


def _hint_block(text: str) -> str:
    """截取 TS 里 ENGINE_HINTS 的内容块（从声明到最近的 ``};``）。"""
    start = text.index("export const ENGINE_HINTS")
    end = text.index("\n};", start)
    return text[start:end]


def _declares(block: str, name: str) -> bool:
    """表内是否登记了该键（兼容带引号与裸键两种写法）。"""
    return f'"{name}"' in block or re.search(rf"^\s*{re.escape(name)}:", block, re.M) is not None


class TranslatorsPayloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.payload: List[Dict[str, Any]] = _build_translators_payload()
        cls.names = [item["name"] for item in cls.payload]

    def test_hidden_engines_excluded(self) -> None:
        """隐藏清单单源：工具引擎必须都收录在 HIDDEN_TRANSLATORS 里，载荷不含任何一个。"""
        for name in UTILITY_ENGINES:
            self.assertIn(name, HIDDEN_TRANSLATORS, f"工具引擎 {name} 未收录进 HIDDEN_TRANSLATORS")
        leaked = [n for n in self.names if n in set(HIDDEN_TRANSLATORS)]
        self.assertEqual(leaked, [])
        # 口径自检：已知隐藏引擎确实没进载荷
        for name in ("rebuildr", "rebuilda", "dump-name", "show-plugs", "recheck"):
            self.assertNotIn(name, self.names)

    def test_payload_covers_catalog(self) -> None:
        """载荷 = 目录清单 - 隐藏引擎，顺序沿用目录字典序。"""
        expected = [n for n in TRANSLATOR_SUPPORTED if n not in set(HIDDEN_TRANSLATORS)]
        self.assertEqual(self.names, expected)
        # 口径自检：解析到的清单非空，否则下面的断言会变成空转
        self.assertGreater(len(self.names), 10)

    def test_first_item_is_full_pipeline(self) -> None:
        """控制台无选中时取载荷首项作为默认后端（ensureBackendSelection），锁定首项口径。"""
        self.assertEqual(self.names[0], "ForGal-full-pipeline")

    def test_every_item_has_display_metadata(self) -> None:
        bad = []
        for item in self.payload:
            label = item.get("label")
            group = item.get("group")
            order = item.get("order")
            if not isinstance(label, str) or not label.strip():
                bad.append(f"{item['name']}: label 缺失或为空")
            if group not in _VALID_GROUPS:
                bad.append(f"{item['name']}: group 非法 {group!r}")
            if not isinstance(order, int) or isinstance(order, bool) or order < 0:
                bad.append(f"{item['name']}: order 非法 {order!r}")
        self.assertEqual(
            bad,
            [],
            "这些后端的展示元数据（label/group/order）非法，请补 GalTransl/__init__.py 的 TRANSLATOR_SUPPORTED",
        )

    def test_order_unique_within_group(self) -> None:
        """order 是组内序号：同组内不得重复，否则前端排序不稳定。"""
        seen: Dict[str, set] = {}
        dup = []
        for item in self.payload:
            bucket = seen.setdefault(item["group"], set())
            if item["order"] in bucket:
                dup.append(f"{item['group']} 组内 order={item['order']} 重复（{item['name']}）")
            bucket.add(item["order"])
        self.assertEqual(dup, [])

    def test_catalog_entries_uniform(self) -> None:
        """目录源头每个引擎（含隐藏项）都登记了 label/group/order，新引擎漏补直接失败。"""
        missing = [
            name
            for name, desc in TRANSLATOR_SUPPORTED.items()
            if not ("label" in desc and "group" in desc and "order" in desc)
        ]
        self.assertEqual(missing, [])


class EngineHintsCoverageTests(unittest.TestCase):
    """ENGINE_HINTS 是前端仅存的本地展示表：核对覆盖与死条目（label/group/order 已入后端，不再核表）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = _ENGINE_DISPLAY_TS.read_text(encoding="utf-8")
        cls.block = _hint_block(cls.text)
        cls.names = [item["name"] for item in _build_translators_payload()]

    def test_every_engine_has_hint(self) -> None:
        missing = [n for n in self.names if not _declares(self.block, n)]
        self.assertEqual(
            missing,
            [],
            f"这些后端缺少短说明（将回退显示长描述），请补 desktop/src/lib/engineDisplay.ts 的 ENGINE_HINTS: {missing}",
        )

    def test_no_stale_hint_entries(self) -> None:
        keys = set(re.findall(r'^\s*"?([A-Za-z][A-Za-z0-9_\-]*)"?:\s', self.block, re.M))
        stale = sorted(keys - set(self.names))
        self.assertEqual(
            stale,
            [],
            f"这些条目的引擎已不在 /api/translators 清单里，请从 ENGINE_HINTS 删除: {stale}",
        )


if __name__ == "__main__":
    unittest.main()
