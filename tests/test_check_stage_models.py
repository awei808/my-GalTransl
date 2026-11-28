"""大阶段独立 API 可用性检测（设置页迁移批次）。

覆盖：
1. `_check_stage_backends_standalone`（新端点 POST /api/projects/:id/check-stage-models
   的实现）：未配置阶段 → ok=True + stages=[]；引用不存在的 profile → ok=False +
   可读错误；有效 profile → 复用 `_check_stage_model_availability` 逐阶段探活，
   同一 profile 只探活一次（其余阶段记「跳过重复检测」）。
2. `_check_model_availability` 的提前 return 分支修复：主后端为本地/特殊端点
   （applicable=False）或主配置无 token 时，此前整段跳过 stageBackends 阶段检测
   （缺口：设置页迁移前阶段检测完全依赖主检测成功），现在也会附带 stages[]，
   且此时主 profile 未真实探活，同名阶段不误报「跳过」而会真实检测。
"""
import asyncio
import unittest
from unittest import mock

try:
    from GalTransl import server_backend
except ImportError:  # 精简环境缺依赖时跳过
    raise unittest.SkipTest("GalTransl 依赖不可用")


class _StubPool:
    """最小令牌池桩：tokens 取自传入 section（剔除示例 key）；探活行为可控。"""

    probe_removes = False

    def __init__(self, cfg, eng_type, section=None):
        tokens = []
        if isinstance(section, dict):
            for t in section.get("tokens") or []:
                if isinstance(t, dict) and "-example-" not in (t.get("token") or ""):
                    tokens.append(t)
        self.tokens = list(tokens)
        self.timeout = 300

    async def checkTokenAvailablity(self, **limits):
        self.limits = limits
        if self.probe_removes:
            self.tokens = []


_PROFILES = {
    "P1": {"OpenAI-Compatible": {"tokens": [{"token": "sk-real-1"}]}},
    "P2": {"OpenAI-Compatible": {"tokens": [{"token": "sk-real-2"}]}},
}


def _fake_cfg(stage_map):
    cfg = mock.MagicMock()
    cfg.keyValues = {"stageBackends": stage_map} if stage_map is not None else {}
    # 主配置 backendSpecific 段（供 _check_model_availability 读取）
    cfg.getBackendConfigSection = mock.MagicMock(return_value={"tokens": []})
    return cfg


def _patch(cfg, profiles=_PROFILES, pool=_StubPool):
    return (
        mock.patch.object(server_backend, "CProjectConfig", mock.Mock(return_value=cfg)),
        mock.patch.object(server_backend, "_read_backend_profiles", mock.Mock(return_value={"profiles": profiles})),
        mock.patch.object(server_backend, "COpenAITokenPool", pool),
    )


class StageBackendsStandaloneTests(unittest.TestCase):
    """POST /check-stage-models 实现层测试（设置页入口，无需选引擎）。"""

    def test_unconfigured_returns_empty_ok_with_hint(self) -> None:
        patches = _patch(_fake_cfg({}))
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_stage_backends_standalone("proj", "config.yaml")
            )
        self.assertTrue(result["ok"])
        self.assertEqual(result["stages"], [])
        self.assertIn("未配置任何阶段独立 API", result["message"])

    def test_missing_profile_reference_reports_readable_error(self) -> None:
        patches = _patch(_fake_cfg({"translate": "已被删除的配置"}))
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_stage_backends_standalone("proj", "config.yaml")
            )
        self.assertFalse(result["ok"])
        stage = result["stages"][0]
        self.assertEqual(stage["stage"], "translate")
        self.assertFalse(stage["ok"])
        self.assertIn("已被删除的配置", stage["message"])
        self.assertIn("不存在", stage["message"])

    def test_valid_profiles_probed_once_per_profile(self) -> None:
        # 两个阶段引用同一 profile：只探活一次，第二个记「跳过重复检测」
        patches = _patch(_fake_cfg({"translate": "P1", "afterTrans": "P1", "proofread": "P2"}))
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_stage_backends_standalone("proj", "config.yaml")
            )
        self.assertTrue(result["ok"])
        by_stage = {s["stage"]: s for s in result["stages"]}
        self.assertTrue(by_stage["translate"]["ok"])
        self.assertEqual((by_stage["translate"]["available"], by_stage["translate"]["total"]), (1, 1))
        self.assertEqual(by_stage["afterTrans"]["available"], -1)
        self.assertIn("跳过重复检测", by_stage["afterTrans"]["message"])
        self.assertTrue(by_stage["proofread"]["ok"])

    def test_all_tokens_unavailable_marks_failure(self) -> None:
        stub = type("_ProbeFailPool", (_StubPool,), {"probe_removes": True})
        patches = _patch(_fake_cfg({"translate": "P1"}), pool=stub)
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_stage_backends_standalone("proj", "config.yaml")
            )
        self.assertFalse(result["ok"])
        stage = result["stages"][0]
        self.assertFalse(stage["ok"])
        self.assertIn("均不可用", stage["message"])


class CheckModelAttachesStagesTests(unittest.TestCase):
    """check-model 提前 return 分支也要附带 stageBackends 检测结果。"""

    def test_local_backend_branch_still_checks_stages(self) -> None:
        # 主后端为本地/特殊端点（不在 NEED_OpenAITokenPool 清单）→ applicable=False，
        # 但阶段引用的是全局 OpenAI 兼容配置，仍需逐一检测且真实探活
        patches = _patch(_fake_cfg({"translate": "P1"}))
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_model_availability("proj", "ForLocalStubEngine", "config.yaml")
            )
        self.assertFalse(result["applicable"])
        self.assertIn("stages", result)
        stage = result["stages"][0]
        self.assertEqual(stage["stage"], "translate")
        self.assertTrue(stage["ok"])
        self.assertEqual(stage["available"], 1)

    def test_no_token_main_branch_still_checks_stages(self) -> None:
        # 主配置无 token（提前 return），阶段引用的 profile 自带 token → 真实探活
        cfg = _fake_cfg({"translate": "P1", "proofread": "P1"})
        patches = _patch(cfg)
        with patches[0], patches[1], patches[2]:
            result = asyncio.run(
                server_backend._check_model_availability("proj", "ForGal-json-translate", "config.yaml")
            )
        self.assertFalse(result["ok"])
        self.assertIn("未配置 AI 令牌", result["message"])
        self.assertIn("stages", result)
        self.assertEqual(len(result["stages"]), 2)
        # 主配置未真实探活：同名阶段（P1）不误报「跳过」，而是真实检测并可用
        self.assertTrue(all(s["ok"] for s in result["stages"]))
        self.assertEqual(result["stages"][0]["available"], 1)

    def test_stage_check_failure_does_not_break_main_result(self) -> None:
        # 阶段检测抛异常时主检测结果不受影响（stages 缺省，不 500）
        cfg = _fake_cfg({"translate": "P1"})
        patches = _patch(cfg)
        exploded = mock.MagicMock(side_effect=RuntimeError("boom"))
        with (
            patches[0],
            patches[1],
            patches[2],
            mock.patch.object(server_backend, "_check_stage_model_availability", exploded),
        ):
            result = asyncio.run(
                server_backend._check_model_availability("proj", "ForLocalStubEngine", "config.yaml")
            )
        self.assertFalse(result["applicable"])
        self.assertNotIn("stages", result)


if __name__ == "__main__":
    unittest.main()
