# -*- coding: utf-8 -*-
"""BaseFixRound 稀疏修复轮基类单元测试。

覆盖（ForJPResidue / ForBRStation / ForImproveTranslation 共享的基类逻辑）：
  - _has_target_problem：问题白名单 + 译文有效性 + skip_check 的统一筛选口径
  - _effective_problem_types：_inject_problem 开关决定是否注入 problem
  - _filter_target_translations：Problem 轮按问题筛选 / Improve 轮按有效译文筛选
  - swapFixToCurrent：修复结果覆盖当前译文、原译文存入 alt_dst
  - batch_translate 集成：筛选 → 独立分桶 → 首轮/续轮 → 稀疏解析 → alt_dst 写入
  - LLM 调用失败：记录错误并跳过本批，不中断整体
"""
import asyncio
import json
import os
import tempfile
import unittest
from types import MethodType, SimpleNamespace
from unittest import mock

from GalTransl.CSentense import CSentense
from GalTransl.Backend.BaseFixRound import (
    CONTEXT_BLOCK_FOOTER,
    CONTEXT_BLOCK_HEADER,
    MAX_FIX_CONTEXT_LINES,
)
from GalTransl.Backend.ForJPResidue import ForJPResidue
from GalTransl.Backend.ForBRStation import ForBRStation
from GalTransl.Backend.ForImproveTranslation import ForImproveTranslation
from GalTransl.server_runtime import RUNTIME_REGISTRY, _normalize_project_dir


class _FakeOpencc:
    """身份转换替身：_normalize_parsed_translation_text 在中文目标语言下调用 convert。"""

    def convert(self, text):
        return text


def make_translator(cls=ForJPResidue):
    """通过 __new__ 打桩稀疏修复轮所需属性，避免重量级初始化。"""
    t = cls.__new__(cls)
    t.pj_config = SimpleNamespace(
        active_workers=0,
        stop_event=None,
        translation_guideline="",
        getProjectDir=lambda: "",
        getKey=lambda key, default=None: default,
    )
    t.eng_type = cls.__name__
    t.system_prompt = "SYSTEM_PROMPT"
    t.trans_prompt = "[translation_guideline]\n[Glossary]\n[plot_metadata]\n[Input]"
    t.source_lang = "Japanese"
    t.target_lang = "Simplified Chinese"
    t.chat_mode = "multi"
    t.conversations = {}
    t._force_first_round_files = set()
    t.file_metadata_map = {}
    t._file_metadata_by_file = {}
    t._file_metadata_loaded = False
    t._global_prompt = None
    t._global_prompt_loaded = False
    t.opencc = _FakeOpencc()
    t.last_translations = {}
    t._captured_input = ""

    def _fake_first_round(self, input_src, gptdict, filename):
        self._captured_input = input_src
        return "FIRST_ROUND_CONTENT\n" + input_src

    t._build_first_round_content = MethodType(_fake_first_round, t)
    t._resolve_file_metadata = MethodType(lambda self, *a, **k: None, t)
    t._format_file_metadata_block = MethodType(lambda self, *a, **k: "", t)
    t._format_global_prompt_block = MethodType(lambda self, *a, **k: "", t)
    t._apply_history_result = MethodType(lambda self, p, *a, **k: p, t)
    t._trim_conversation = MethodType(lambda self, conv, *a, **k: conv, t)
    t._build_idx_tip = MethodType(lambda self, lst, *a, **k: "1~2", t)
    t._record_round_runtime_error = MethodType(lambda self, *a, **k: None, t)
    t.get_last_chatbot_model = MethodType(lambda self, *a, **k: "m", t)
    return t


def make_tran(index, problem, pre_dst, post_src="src", skip_check=False):
    t = CSentense(post_src, index=index)
    t.post_src = post_src
    t.pre_dst = pre_dst
    t.problem = problem
    t.skip_check = skip_check
    t.alt_dst = ""
    t.proofread_zh = ""
    return t


class HasTargetProblemTests(unittest.TestCase):
    """_has_target_problem：按问题白名单 + 译文有效性统一筛选。"""

    def test_hits_matching_problem_type(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "残留日文：です", "译文")
        self.assertTrue(t._has_target_problem(tran))

    def test_misses_other_problem_type(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "换行位置异常：第1行", "译文")
        self.assertFalse(t._has_target_problem(tran))

    def test_misses_no_problem(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "", "译文")
        self.assertFalse(t._has_target_problem(tran))

    def test_misses_empty_dst(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "残留日文：です", "")
        self.assertFalse(t._has_target_problem(tran))

    def test_misses_failed_dst(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "残留日文：です", "(Failed) 译文")
        self.assertFalse(t._has_target_problem(tran))

    def test_misses_skip_check(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "残留日文：です", "译文", skip_check=True)
        self.assertFalse(t._has_target_problem(tran))


class EffectiveProblemTypesTests(unittest.TestCase):
    """_effective_problem_types：是否注入 problem 由 _inject_problem 决定。"""

    def test_jp_residue_does_not_inject(self) -> None:
        t = make_translator(ForJPResidue)
        self.assertIsNone(t._effective_problem_types())

    def test_br_station_injects_its_problem_types(self) -> None:
        from GalTransl.ConfigHelper import CProblemType

        t = make_translator(ForBRStation)
        self.assertEqual(t._effective_problem_types(), [CProblemType.换行位置异常])

    def test_improve_injects_when_enabled(self) -> None:
        from GalTransl.ConfigHelper import CProblemType

        t = make_translator(ForImproveTranslation)
        t.pj_config.getKey = (
            lambda key, default=None: "残留日文, 用词不当"
            if key == "gpt.problemInjectTypes"
            else True
        )
        types = t._effective_problem_types()
        self.assertEqual([p.name for p in types], ["残留日文", "用词不当"])

    def test_improve_no_inject_when_disabled(self) -> None:
        t = make_translator(ForImproveTranslation)
        self.assertIsNone(t._effective_problem_types())


class FilterTargetTranslationsTests(unittest.TestCase):
    """Problem 轮按问题筛选；Improve 轮按有效译文筛选（不依赖 problem）。"""

    def test_problem_round_filters_by_problem(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [
            make_tran(1, "残留日文：です", "译1"),
            make_tran(2, "换行位置异常：第1行", "译2"),
            make_tran(3, "残留日文：です", "译3", skip_check=True),
        ]
        kept = t._filter_target_translations(trans_list)
        self.assertEqual([tr.index for tr in kept], [1])

    def test_improve_round_filters_all_valid(self) -> None:
        t = make_translator(ForImproveTranslation)
        trans_list = [
            make_tran(1, "", "译1"),
            make_tran(2, "残留日文：です", "译2"),
            make_tran(3, "", "译3", skip_check=True),
            make_tran(4, "", ""),
            make_tran(5, "", "(Failed) 译5"),
        ]
        kept = t._filter_target_translations(trans_list)
        self.assertEqual([tr.index for tr in kept], [1, 2])


class SwapFixToCurrentTests(unittest.TestCase):
    """swapFixToCurrent 开启时：修复结果覆盖当前译文，原译文存入 alt_dst。"""

    def test_swap_overwrites_pre_dst(self) -> None:
        t = make_translator(ForJPResidue)
        t.pj_config.getKey = lambda key, default=None: True
        tran = make_tran(1, "残留日文：です", "旧译文")
        ok = t._apply_better_result(tran, "旧译文", "新译文", 1)
        self.assertTrue(ok)
        self.assertEqual(tran.pre_dst, "新译文")
        self.assertEqual(tran.alt_dst, "旧译文")

    def test_swap_prefers_proofread_zh(self) -> None:
        t = make_translator(ForJPResidue)
        t.pj_config.getKey = lambda key, default=None: True
        tran = make_tran(1, "残留日文：です", "初译")
        tran.proofread_zh = "校对"
        t._apply_better_result(tran, "校对", "新译文", 1)
        self.assertEqual(tran.proofread_zh, "新译文")
        self.assertEqual(tran.pre_dst, "初译")
        self.assertEqual(tran.alt_dst, "校对")

    def test_no_swap_writes_alt_dst_only(self) -> None:
        t = make_translator(ForJPResidue)
        tran = make_tran(1, "残留日文：です", "旧译文")
        t._apply_better_result(tran, "旧译文", "新译文", 1)
        self.assertEqual(tran.alt_dst, "新译文")
        self.assertEqual(tran.pre_dst, "旧译文")


class BatchTranslateIntegrationTests(unittest.IsolatedAsyncioTestCase):
    """batch_translate 集成：筛选 → 独立分桶 → 首轮/续轮 → 稀疏解析 → alt_dst。"""

    async def _run(self, t, trans_list, llm_resp, num_per_request=100):
        called = []

        async def fake_call_llm(self, messages, filename, idx_tip, *_a, **_k):
            called.append(messages)
            return llm_resp, SimpleNamespace(model_name="m", domain="x")

        t._call_llm = MethodType(fake_call_llm, t)
        await t.batch_translate("f.json", "f.json", trans_list, num_per_request, gpt_dic=None)
        return called

    async def test_filters_and_writes_alt_dst(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [
            make_tran(1, "残留日文：です", "译1"),
            make_tran(2, "词频过高", "译2"),
        ]
        called = await self._run(
            t,
            trans_list,
            '{"id": 1, "better": "修复译1"}',
        )
        self.assertEqual(len(called), 1)
        self.assertEqual(trans_list[0].alt_dst, "修复译1")
        self.assertEqual(trans_list[1].alt_dst, "")  # 非目标句不处理

    async def test_first_round_uses_dedicated_prompt(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        called = await self._run(t, trans_list, "")
        user_content = called[0][-1]["content"]
        self.assertTrue(user_content.startswith("FIRST_ROUND_CONTENT"))

    async def test_second_batch_uses_plain_input(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [
            make_tran(1, "残留日文：です", "译1"),
            make_tran(2, "残留日文：です", "译2"),
        ]
        called = await self._run(t, trans_list, "", num_per_request=1)
        self.assertEqual(len(called), 2)
        second_user = called[1][-1]["content"]
        self.assertNotIn("FIRST_ROUND_CONTENT", second_user)

    async def test_llm_failure_skips_batch_and_continues(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [
            make_tran(1, "残留日文：です", "译1"),
            make_tran(2, "残留日文：です", "译2"),
        ]
        calls = {"count": 0}

        async def fake_call_llm(self, messages, filename, idx_tip, *_a, **_k):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("boom")
            return '{"id": 2, "better": "修复译2"}', SimpleNamespace(
                model_name="m", domain="x"
            )

        t._call_llm = MethodType(fake_call_llm, t)
        await t.batch_translate("f.json", "f.json", trans_list, 1, gpt_dic=None)
        self.assertEqual(calls["count"], 2)  # 第一批失败后第二批继续
        self.assertEqual(trans_list[1].alt_dst, "修复译2")

    async def test_zero_targets_skips_llm(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [make_tran(1, "词频过高", "译1")]
        calls = {"flag": False}

        async def fail_if_called(self, *a, **_k):
            calls["flag"] = True
            raise AssertionError("无可处理句子时应提前返回")

        t._call_llm = MethodType(fail_if_called, t)
        await t.batch_translate("f.json", "f.json", trans_list, 100, gpt_dic=None)
        self.assertFalse(calls["flag"])

    async def test_empty_code_block_is_not_format_error(self) -> None:
        # 提示词约定「若整批无需修复，输出空代码块即可」：空代码块 = 无命中，
        # 不得触发 _warn_on_zero_found 告警（残缺/同行空块均归一为空响应）
        t = make_translator(ForJPResidue)
        recorded = []
        t._record_round_runtime_error = MethodType(
            lambda self, *a, **k: recorded.append((a, k)), t
        )
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        for resp in ('```jsonline\n\n```', '```jsonline\n```', '```jsonline ```'):
            with self.subTest(resp=resp):
                recorded.clear()
                await self._run(t, trans_list, resp)
                self.assertEqual(recorded, [])

    async def test_actual_text_with_zero_hits_still_warns(self) -> None:
        # 模型输出了实质内容但 0 命中（如纯解释文字）：格式异常，仍告警
        t = make_translator(ForJPResidue)
        recorded = []
        t._record_round_runtime_error = MethodType(
            lambda self, *a, **k: recorded.append((a, k)), t
        )
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        await self._run(t, trans_list, "所有句子都无需修复，不需要输出任何内容")
        self.assertEqual(len(recorded), 1)

    async def test_echo_exact_match_before_normalization(self) -> None:
        # P1 回归：opencc 简繁转换会改写中日同形汉字（後で→后で），
        # 导致归一化后 normalized != post_src 而绕过回显过滤；
        # 归一化前的精确比较必须命中并跳过
        t = make_translator(ForJPResidue)
        _orig_opencc = t.opencc

        class _CnOpencc:
            def convert(self, text):
                return text.replace("後で", "后で").replace("時計", "时计")

        t.opencc = _CnOpencc()
        try:
            # post_src 与 better 完全相同（整批回显原文），opencc 会改写 better
            trans_list = [
                make_tran(1, "後で", "译1"),
                make_tran(2, "時計", "译2"),
            ]
            resp = (
                '{"id": 1, "better": "後で"}\n'
                '{"id": 2, "better": "時計"}'
            )
            await self._run(t, trans_list, resp)
            # 两句均被精确回显过滤拦截，alt_dst 不写入
            self.assertEqual(trans_list[0].alt_dst, "")
            self.assertEqual(trans_list[1].alt_dst, "")
        finally:
            t.opencc = _orig_opencc

    async def test_batch_echo_degradation_resets_conversation(self) -> None:
        # P2+P3：整批回显（found_count > 0 且 success_count == 0）时，
        # 应告警并 reset_conversation，回显响应不进入对话历史
        # better 含换行符，精确比较不命中（found_count 递增），
        # 但归一化后等于 post_src，被归一化后回显过滤拦截（success_count 不递增）
        t = make_translator(ForJPResidue)
        recorded = []
        t._record_round_runtime_error = MethodType(
            lambda self, *a, **k: recorded.append((a, k)), t
        )
        # post_src 含真实换行符，n_symbol 检测为 \n；
        # better 含 <br>，精确比较不命中（found_count 递增），
        # 归一化后 <br>→\n，等于 post_src，被回显过滤拦截（success_count 不递增）
        trans_list = [
            make_tran(1, "残留日文：です", "译1", post_src="src\n"),
            make_tran(2, "残留日文：です", "译2", post_src="src\n"),
        ]
        resp = (
            '{"id": 1, "better": "src<br>"}\n'
            '{"id": 2, "better": "src<br>"}'
        )
        await self._run(t, trans_list, resp)
        # 触发退化告警
        self.assertEqual(len(recorded), 1)
        self.assertIn("整批回显", recorded[0][0][2])
        # 对话已重置（key 被移除）
        self.assertNotIn("f.json", t.conversations)
        # alt_dst 未被污染
        self.assertEqual(trans_list[0].alt_dst, "")
        self.assertEqual(trans_list[1].alt_dst, "")


class EchoThresholdTests(unittest.TestCase):
    """_is_echo_response（保留供 ForSemCheck 等独立回显实现使用）阈值行为回归。"""

    def test_threshold_attribute_effective(self) -> None:
        # 回归：阈值必须读类属性（子类可覆盖），而非硬编码 0.9
        t = make_translator(ForJPResidue)
        self.assertTrue(t._is_echo_response(36, 40))  # 默认 0.9
        self.assertFalse(t._is_echo_response(35, 40))
        t._echo_hit_ratio = 1.0
        self.assertTrue(t._is_echo_response(40, 40))
        self.assertFalse(t._is_echo_response(36, 40))
        t._echo_hit_ratio = 0.5
        self.assertTrue(t._is_echo_response(20, 40))


def make_linked_trans(count, problem_at=()):
    """构建带前后句链接的句子列表（index 从 1 起）。"""
    trans_list = []
    for i in range(1, count + 1):
        t = make_tran(
            i,
            "残留日文：です" if i in problem_at else "",
            f"译{i}",
            post_src=f"原文{i}",
        )
        if trans_list:
            t.prev_tran = trans_list[-1]
            trans_list[-1].next_tran = t
        trans_list.append(t)
    return trans_list


def context_ids_of(block: str) -> list:
    """解析上下文块的 JSON 行，返回 id 列表。"""
    return [
        json.loads(line)["id"] for line in block.splitlines()[1:-1]
    ]


class ResolveProblemContextLinesTests(unittest.TestCase):
    """_resolve_problem_context_lines：开关/条数配置收敛口径。"""

    def _translator(self, values: dict):
        t = make_translator(ForJPResidue)
        t.pj_config = SimpleNamespace(
            active_workers=0,
            stop_event=None,
            translation_guideline="",
            getProjectDir=lambda: "",
            getKey=lambda key, default=None: values.get(key, default),
        )
        return t

    def test_defaults_when_unconfigured(self) -> None:
        # 缺省开、默认前后各 4 句（配置模板同口径）
        self.assertEqual(self._translator({})._resolve_problem_context_lines(), 4)

    def test_switch_disabled_returns_zero(self) -> None:
        self.assertEqual(
            self._translator(
                {"gpt.fixIncludeContext": False}
            )._resolve_problem_context_lines(),
            0,
        )

    def test_lines_zero_disables(self) -> None:
        self.assertEqual(
            self._translator({"gpt.fixContextLines": 0})._resolve_problem_context_lines(),
            0,
        )

    def test_lines_negative_clamped_to_zero(self) -> None:
        self.assertEqual(
            self._translator({"gpt.fixContextLines": -3})._resolve_problem_context_lines(),
            0,
        )

    def test_lines_clamped_to_max(self) -> None:
        self.assertEqual(
            self._translator({"gpt.fixContextLines": 99})._resolve_problem_context_lines(),
            MAX_FIX_CONTEXT_LINES,
        )

    def test_invalid_lines_falls_back_default(self) -> None:
        self.assertEqual(
            self._translator(
                {"gpt.fixContextLines": "abc"}
            )._resolve_problem_context_lines(),
            4,
        )


class ProblemContextBlockTests(unittest.TestCase):
    """_build_problem_context_block：前后邻居窗口、去重与字段口径。"""

    def test_window_covers_both_sides_in_file_order(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = make_linked_trans(10, problem_at=(5,))
        block = t._build_problem_context_block([trans_list[4]], "", True, 4)
        lines = block.splitlines()
        self.assertEqual(lines[0], CONTEXT_BLOCK_HEADER)
        self.assertEqual(lines[-1], CONTEXT_BLOCK_FOOTER)
        self.assertEqual(context_ids_of(block), [1, 2, 3, 4, 6, 7, 8, 9])
        for obj in (json.loads(x) for x in lines[1:-1]):
            self.assertIn("src", obj)
            self.assertIn("dst", obj)
            self.assertNotIn("name", obj)  # 无说话人时不注入 name

    def test_adjacent_batch_sentences_dedup_without_recount(self) -> None:
        # 相邻问题句互为批内句（跳过不占条数），窗口重叠部分去重，
        # 每侧各取满 4 句而非把窗口越推越远
        t = make_translator(ForJPResidue)
        trans_list = make_linked_trans(14, problem_at=(5, 6))
        batch = [trans_list[4], trans_list[5]]
        block = t._build_problem_context_block(batch, "", True, 4)
        self.assertEqual(context_ids_of(block), [1, 2, 3, 4, 7, 8, 9, 10])

    def test_empty_neighbor_skipped_without_counting(self) -> None:
        # 空文本句无上下文价值：跳过且不占窗口条数
        t = make_translator(ForJPResidue)
        trans_list = make_linked_trans(10, problem_at=(6,))
        trans_list[4].post_src = ""
        block = t._build_problem_context_block([trans_list[5]], "", True, 4)
        self.assertEqual(context_ids_of(block), [1, 2, 3, 4, 7, 8, 9, 10])

    def test_include_src_false_omits_src(self) -> None:
        # 纯译文修复模式（如换行修复）：上下文同样不带 src
        t = make_translator(ForBRStation)
        trans_list = make_linked_trans(6, problem_at=(3,))
        block = t._build_problem_context_block([trans_list[2]], "", False, 4)
        for obj in (json.loads(x) for x in block.splitlines()[1:-1]):
            self.assertNotIn("src", obj)
            self.assertIn("dst", obj)

    def test_zero_max_lines_returns_empty(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = make_linked_trans(3, problem_at=(2,))
        self.assertEqual(
            t._build_problem_context_block([trans_list[1]], "", True, 0), ""
        )

    def test_unlinked_sentences_return_empty(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = [make_tran(i, "残留日文：です", "译") for i in range(1, 4)]
        self.assertEqual(
            t._build_problem_context_block(trans_list, "", True, 4), ""
        )


class FixChangeRecordTests(unittest.IsolatedAsyncioTestCase):
    """采纳点写入运行时修复报告：字段口径、writes_main 判定与 best-effort 语义。"""

    def setUp(self) -> None:
        self.project_dir = tempfile.mkdtemp(prefix="fix_report_proj_")
        # 模拟任务已启动：reset_runtime_project 已为项目重建 RuntimeState（空报告）
        RUNTIME_REGISTRY.reset_project(self.project_dir)

    def tearDown(self) -> None:
        # 测试专用清理：移除本用例的项目运行态，避免临时目录残留进后续用例
        RUNTIME_REGISTRY._states.pop(_normalize_project_dir(self.project_dir), None)

    def _translator(self, swap: bool = False) -> ForJPResidue:
        t = make_translator(ForJPResidue)
        t.pj_config.runtime_project_dir = self.project_dir
        if swap:
            t.pj_config.getKey = lambda key, default=None: True
        return t

    async def _run(self, t, trans_list, llm_resp, num_per_request=100) -> None:
        async def fake_call_llm(self, messages, filename, idx_tip, *_a, **_k):
            return llm_resp, SimpleNamespace(model_name="m", domain="x")

        t._call_llm = MethodType(fake_call_llm, t)
        await t.batch_translate(
            "f.json", "f.json", trans_list, num_per_request, gpt_dic=None
        )

    def _snapshot(self) -> dict:
        return RUNTIME_REGISTRY.get_fix_report_snapshot(self.project_dir)

    async def test_applied_change_recorded(self) -> None:
        t = self._translator()
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        await self._run(t, trans_list, '{"id": 1, "better": "修复译1"}')
        snap = self._snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["finished_at"], "")  # 任务未收尾，报告仍打开
        group = snap["files"][0]
        self.assertEqual(group["filename"], "f.json")
        self.assertEqual(group["count"], 1)
        self.assertFalse(group["truncated"])
        entry = group["entries"][0]
        self.assertEqual(entry["index"], 1)
        self.assertEqual(entry["old_dst"], "译1")
        self.assertEqual(entry["new_dst"], "修复译1")
        self.assertEqual(entry["backend"], "ForJPResidue")
        self.assertEqual(entry["post_src"], "src")
        self.assertEqual(entry["problems"], "残留日文：です")
        self.assertEqual(entry["writes_main"], False)  # 默认只写 alt_dst
        # 报告记录不改变修复行为本身
        self.assertEqual(trans_list[0].alt_dst, "修复译1")

    async def test_writes_main_true_when_swap(self) -> None:
        t = self._translator(swap=True)
        trans_list = [make_tran(1, "残留日文：です", "旧译文")]
        await self._run(t, trans_list, '{"id": 1, "better": "新译文"}')
        entry = self._snapshot()["files"][0]["entries"][0]
        self.assertEqual(entry["writes_main"], True)
        # swap 行为本身不变：主译文覆盖、旧译文入 alt_dst
        self.assertEqual(trans_list[0].pre_dst, "新译文")
        self.assertEqual(trans_list[0].alt_dst, "旧译文")

    async def test_no_filename_keeps_legacy_signature_silent(self) -> None:
        # 历史 3 参直调（无 filename）不写报告，也不报错
        t = self._translator()
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = t._parse_fix_response(
            '{"id":1,"better":"修复译1"}', trans_list, ""
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(trans_list[0].alt_dst, "修复译1")
        self.assertEqual(self._snapshot()["total"], 0)

    async def test_record_failure_does_not_break_apply(self) -> None:
        t = self._translator()
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        with mock.patch(
            "GalTransl.server_runtime.record_fix_change",
            side_effect=RuntimeError("boom"),
        ):
            await self._run(t, trans_list, '{"id": 1, "better": "修复译1"}')
        # 记录失败只打 debug 日志，修复结果照常应用
        self.assertEqual(trans_list[0].alt_dst, "修复译1")
        self.assertEqual(self._snapshot()["total"], 0)

    async def test_improve_round_records_without_problems(self) -> None:
        # 改进轮（BaseImproveRound）：不按问题筛选，problems 可为空串，恒只写 alt_dst
        t = make_translator(ForImproveTranslation)
        t.pj_config.runtime_project_dir = self.project_dir
        trans_list = [make_tran(1, "", "译1")]
        await self._run(t, trans_list, '{"id": 1, "better": "改进译1"}')
        entry = self._snapshot()["files"][0]["entries"][0]
        self.assertEqual(entry["backend"], "ForImproveTranslation")
        self.assertEqual(entry["problems"], "")
        self.assertEqual(entry["writes_main"], False)
        self.assertEqual(entry["new_dst"], "改进译1")
        self.assertEqual(trans_list[0].alt_dst, "改进译1")


class BatchTranslateContextInjectionTests(unittest.IsolatedAsyncioTestCase):
    """batch_translate 集成：问题修复轮输入最前附带上下文，改进轮不附带。"""

    async def _run(self, t, trans_list, llm_resp, num_per_request=100):
        async def fake_call_llm(self, messages, filename, idx_tip, *_a, **_k):
            return llm_resp, SimpleNamespace(model_name="m", domain="x")

        t._call_llm = MethodType(fake_call_llm, t)
        await t.batch_translate(
            "f.json", "f.json", trans_list, num_per_request, gpt_dic=None
        )
        return t

    async def test_fix_round_prepends_context(self) -> None:
        t = make_translator(ForJPResidue)
        trans_list = make_linked_trans(6, problem_at=(3,))
        resp = '{"id": 3, "better": "新译三"}'
        await self._run(t, trans_list, resp)
        self.assertIn(CONTEXT_BLOCK_HEADER, t._captured_input)
        self.assertIn(CONTEXT_BLOCK_FOOTER, t._captured_input)
        self.assertIn('"id": 4', t._captured_input)  # 上下文邻居行
        # 上下文块位于批内带锚点行之前
        self.assertLess(
            t._captured_input.index(CONTEXT_BLOCK_FOOTER),
            t._captured_input.index('"id": 3'),
        )
        # 上下文行不参与解析：命中句正常写 alt_dst
        self.assertEqual(trans_list[2].alt_dst, "新译三")

    async def test_fix_round_context_disabled(self) -> None:
        t = make_translator(ForJPResidue)
        t.pj_config = SimpleNamespace(
            active_workers=0,
            stop_event=None,
            translation_guideline="",
            getProjectDir=lambda: "",
            getKey=lambda key, default=None: (
                False if key == "gpt.fixIncludeContext" else default
            ),
        )
        trans_list = make_linked_trans(6, problem_at=(3,))
        resp = '{"id": 3, "better": "新译三"}'
        await self._run(t, trans_list, resp)
        self.assertNotIn(CONTEXT_BLOCK_HEADER, t._captured_input)

    async def test_improve_round_no_context(self) -> None:
        t = make_translator(ForImproveTranslation)
        trans_list = make_linked_trans(6)
        resp = '{"id": 3, "better": "新译三"}'
        await self._run(t, trans_list, resp)
        self.assertNotIn(CONTEXT_BLOCK_HEADER, t._captured_input)


class AnchorAndSerialGuardTests(unittest.TestCase):
    """锚点↔id 配对校验与相邻句串行守卫：拦「把相邻句的改写挂错 id」的串行输出。

    实测错位形态（魔王的地下要塞2 サファイア＿１６）：模型改写第 N+1 句内容、
    id 却写成本句（锚点对、id 错）由锚点校验拦截；锚点与 id 都对而内容是相邻句
    改写的残余由串行守卫兜底。
    """

    def setUp(self) -> None:
        self.t = make_translator(ForJPResidue)

    def test_anchor_match_applies(self) -> None:
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "修复译1"}', trans_list, "", sig_list=["a1b"]
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(trans_list[0].alt_dst, "修复译1")

    def test_anchor_mismatch_dropped_and_counted_into_found(self) -> None:
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = self.t._parse_fix_response(
            'zz9|{"id": 1, "better": "修复译1"}', trans_list, "", sig_list=["a1b"]
        )
        # 锚点不属于该 id 的输入行 → 整行丢弃；计入 found 使整批被拦可触发退化告警
        self.assertEqual((success, found), (0, 1))
        self.assertEqual(trans_list[0].alt_dst, "")

    def test_line_without_anchor_still_applies(self) -> None:
        # 无锚点行不校验（兼容推理正文捞行与历史直调，零误拦优先）
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = self.t._parse_fix_response(
            '{"id": 1, "better": "修复译1"}', trans_list, "", sig_list=["a1b"]
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(trans_list[0].alt_dst, "修复译1")

    def test_no_sig_list_skips_anchor_check(self) -> None:
        # 未提供 sig_list（历史 3 参直调）时不校验锚点
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = self.t._parse_fix_response(
            'zz9|{"id": 1, "better": "修复译1"}', trans_list, ""
        )
        self.assertEqual((success, found), (1, 1))

    def test_neighbor_serial_guard_drops_copied_neighbor(self) -> None:
        # better ≈ 后邻句译文（实测形态：模型把下一句的译文挂到本句 id）→ 丢弃
        t1 = make_tran(1, "", "今晚的月色真美", post_src="今夜は月が綺麗だね")
        t2 = make_tran(2, "", "她说她昨天已经回家了", post_src="昨日はもう帰ったと言っていた")
        t1.next_tran = t2
        t2.prev_tran = t1
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "她说她昨天已经回家了呀"}',
            [t1],
            "",
            sig_list=["a1b"],
        )
        self.assertEqual((success, found), (0, 1))
        self.assertEqual(t1.alt_dst, "")

    def test_neighbor_serial_guard_covers_neighbor_src(self) -> None:
        # better ≈ 前邻句原文（串行守卫同时比对相邻句原文）→ 丢弃
        t0 = make_tran(0, "", "开场白", post_src="ここは夜の図書館")
        t1 = make_tran(1, "", "普通译文")
        t0.next_tran = t1
        t1.prev_tran = t0
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "ここは夜の図書館です"}',
            [t1],
            "",
            sig_list=["a1b"],
        )
        self.assertEqual((success, found), (0, 1))
        self.assertEqual(t1.alt_dst, "")

    def test_neighbor_serial_guard_skips_same_src_neighbor(self) -> None:
        # 邻句与本句原文相同（重复台词）：改写与邻句译文天然高相似（本例 ratio≈0.94
        # 会命中守卫），同原文跳过分支生效后不拦——文本须 ≥6 字以隔离短文本跳过分支
        t1 = make_tran(1, "", "早上好", post_src="おはようございます")
        t2 = make_tran(2, "", "早上好呀今天真好", post_src="おはようございます")
        t1.next_tran = t2
        t2.prev_tran = t1
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "早上好呀今天真好啊"}', [t1], "", sig_list=["a1b"]
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(t1.alt_dst, "早上好呀今天真好啊")

    def test_neighbor_serial_guard_skips_short_text(self) -> None:
        # 任一侧去空白后 <6 字的超短文本：ratio 对标点差异波动大，跳过该侧比较
        t1 = make_tran(1, "", "今晚的月色真美")
        t2 = make_tran(2, "", "早上好", post_src="おはよう")
        t1.next_tran = t2
        t2.prev_tran = t1
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "早上好！"}', [t1], "", sig_list=["a1b"]
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(t1.alt_dst, "早上好！")

    def test_neighbor_serial_guard_allows_normal_rewrite(self) -> None:
        t1 = make_tran(1, "", "今晚的月色真美")
        t2 = make_tran(2, "", "她说她昨天已经回家了")
        t1.next_tran = t2
        t2.prev_tran = t1
        success, found = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "今晚月亮真漂亮啊"}', [t1], "", sig_list=["a1b"]
        )
        self.assertEqual((success, found), (1, 1))
        self.assertEqual(t1.alt_dst, "今晚月亮真漂亮啊")

    def test_serial_guard_off_when_ratio_none(self) -> None:
        t1 = make_tran(1, "", "今晚的月色真美")
        t2 = make_tran(2, "", "她说她昨天已经回家了")
        t1.next_tran = t2
        t2.prev_tran = t1
        self.t._serial_guard_ratio = None
        success, _ = self.t._parse_fix_response(
            'a1b|{"id": 1, "better": "她说她昨天已经回家了呀"}',
            [t1],
            "",
            sig_list=["a1b"],
        )
        self.assertEqual(success, 1)

    def test_sig_list_length_mismatch_skips_anchor_check(self) -> None:
        # sig_list 与批次长度不匹配（防御路径）：不校验，保持旧行为
        trans_list = [make_tran(1, "残留日文：です", "译1")]
        success, found = self.t._parse_fix_response(
            'zz9|{"id": 1, "better": "修复译1"}', trans_list, "", sig_list=["a1b", "c2d"]
        )
        self.assertEqual((success, found), (1, 1))


if __name__ == "__main__":
    unittest.main()
