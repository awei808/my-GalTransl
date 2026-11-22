# -*- coding: utf-8 -*-
"""ForSemCheck 语义差异检测的单元测试。

覆盖：
  - _parse_fix_response：按 id 稀疏解析（id/reason），占位 reason 归一为哨兵 "1"
  - 脏 JSON 容错（尾随垃圾 / 前置思考文字）与未知 id 跳过
  - find_problems 认领：suspected_error 非空 → 输出「疑似错误」问题
  - _filter_target_translations：全量已译句（含 h 场景），排除无译文/Failed/skip_check
  - batch_translate：主翻译令牌池无可用 token 时降级跳过（不发请求、保留旧标记）；可用时清旧标记（幂等）
  - 单轮 user 提示词：只注入任务说明与批次 input，不注入术语表/批次元数据/历史/规范等
  - Cache._build_cache_obj：suspected_error 随快照落盘
"""
import asyncio
import re
import unittest
from unittest.mock import AsyncMock, Mock, patch

from GalTransl.CSentense import CSentense
from GalTransl.Cache import _build_cache_obj
from GalTransl.Problem import find_problems
from GalTransl.ConfigHelper import CProblemType
from GalTransl.Backend.Prompts import FORGAL_JSON_SEMCHECK_PROMPT
from GalTransl.Backend.ForSemCheck import ForSemCheck


class _FakePjConfig:
    """find_problems 配置替身：仅启用「疑似错误」检测项。

    getProblemAnalyzeConfig 与真实 CProjectConfig 一致返回 CProblemType 枚举列表。
    """

    def getProblemAnalyzeArinashiDict(self) -> dict:
        return {}

    def getProblemAnalyzeConfig(self, key: str) -> list:
        return [CProblemType.疑似错误] if key == "problemList" else []

    def hasProblemAnalyzeConfig(self, key: str) -> bool:
        return True

    def getKey(self, key: str):
        # 测试默认不配置批次相关键，返回 None 以触发回退逻辑
        return None


def _make_parser() -> ForSemCheck:
    """绕过重型 __init__，仅装配 _parse_fix_response / 筛选所需属性。"""
    obj = object.__new__(ForSemCheck)
    obj._log_tag = "[语义检测]"
    obj._disabled_reason = ""
    obj.pj_config = _FakePjConfig()
    return obj


def _trans(index: int, pre_dst: str = "译文", post_src: str = "原文") -> CSentense:
    t = CSentense(f"src{index}", index=index)
    t.post_src = post_src
    t.pre_dst = pre_dst
    t.proofread_zh = ""
    t.suspected_error = ""
    return t


class ParseSemcheckJsonlineTests(unittest.TestCase):
    def test_hit_sets_suspected_error_default_one(self) -> None:
        parser = _make_parser()
        trans = _trans(3)
        line = 'tma|{"id": 3}'
        success, found = parser._parse_fix_response(line, [trans], "\r\n")
        self.assertEqual(found, 1)
        self.assertEqual(success, 1)
        self.assertEqual(trans.suspected_error, "1")

    def test_hit_with_reason_keeps_reason(self) -> None:
        parser = _make_parser()
        trans = _trans(12)
        line = '1mj|{"id": 12, "reason": "译文串行"}'
        success, found = parser._parse_fix_response(line, [trans], "\r\n")
        self.assertEqual(found, 1)
        self.assertEqual(trans.suspected_error, "译文串行")

    def test_reason_halfwidth_commas_normalized(self) -> None:
        # reason 自带半角逗号：落盘即转全角，与 tone_issue 同口径（problem 按半角逗号分隔类型）
        parser = _make_parser()
        trans = _trans(41)
        line = r'1mj|{"id": 41, "reason": "语义反转：我的事无所谓→我的事就别提了,漏译：少了一句"}'
        parser._parse_fix_response(line, [trans], "\r\n")
        self.assertEqual(
            trans.suspected_error, "语义反转：我的事无所谓→我的事就别提了，漏译：少了一句"
        )

    def test_placeholder_reason_normalized_to_one(self) -> None:
        # 旧版固定文案 "疑似错误" / 数字占位 "1" 均归一为哨兵 "1"
        parser = _make_parser()
        trans_list = [_trans(2), _trans(3)]
        text = 'a1b|{"id": 2, "reason": "疑似错误"}\nc2d|{"id": 3, "reason": "1"}'
        parser._parse_fix_response(text, trans_list, "\r\n")
        self.assertEqual(trans_list[0].suspected_error, "1")
        self.assertEqual(trans_list[1].suspected_error, "1")

    def test_sparse_by_id_order_irrelevant(self) -> None:
        parser = _make_parser()
        trans_list = [_trans(3), _trans(12), _trans(14)]
        text = "\n".join(
            [
                'tc7|{"id": 14}',
                'tma|{"id": 3, "reason": "漏译"}',
                '1mj|{"id": 12}',
            ]
        )
        success, found = parser._parse_fix_response(text, trans_list, "\r\n")
        self.assertEqual(found, 3)
        self.assertEqual(success, 3)
        self.assertEqual(trans_list[0].suspected_error, "漏译")
        self.assertEqual(trans_list[1].suspected_error, "1")
        self.assertEqual(trans_list[2].suspected_error, "1")

    def test_trailing_garbage_and_leading_text_tolerated(self) -> None:
        parser = _make_parser()
        trans = _trans(94)
        text = (
            '思考一下：p4c|{"id": 94, "reason": "含义相反"}</br>；\n'
        )
        success, found = parser._parse_fix_response(text, [trans], "\r\n")
        self.assertEqual(found, 1)
        self.assertEqual(trans.suspected_error, "含义相反")

    def test_unknown_id_skipped(self) -> None:
        parser = _make_parser()
        trans = _trans(1)
        line = 'nnk|{"id": 999}'
        success, found = parser._parse_fix_response(line, [trans], "\r\n")
        self.assertEqual(found, 0)
        self.assertEqual(trans.suspected_error, "")

    def test_non_json_line_skipped(self) -> None:
        parser = _make_parser()
        trans = _trans(1)
        line = "纯文本没有 JSON"
        success, found = parser._parse_fix_response(line, [trans], "\r\n")
        self.assertEqual(found, 0)
        self.assertEqual(trans.suspected_error, "")


class FilterTargetTranslationsTests(unittest.TestCase):
    def test_all_translated_included_including_h_scene(self) -> None:
        parser = _make_parser()
        # index=50 处于 H 区间（1-100）内，语义检测不区分 h 场景，照常筛选
        trans_list = [
            _trans(1, "正常译文", "原文1"),
            _trans(50, "h场景译文", "h原文"),
            _trans(2, "", "无译文原文"),  # pre_dst 为空 → 排除
        ]
        trans_list[0].skip_check = True  # 跳过检查 → 排除
        targets = parser._filter_target_translations(trans_list)
        self.assertEqual([t.index for t in targets], [50])

    def test_failed_prefix_excluded(self) -> None:
        parser = _make_parser()
        trans = _trans(5, "(Failed) 翻译失败", "原文")
        targets = parser._filter_target_translations([trans])
        self.assertEqual(targets, [])


class FindProblemsClaimTests(unittest.TestCase):
    def test_reason_claimed_into_problem_text(self) -> None:
        trans = _trans(1)
        trans.suspected_error = "译文串行"
        find_problems([trans], _FakePjConfig())
        self.assertEqual(trans.problem, "疑似错误：译文串行")

    def test_placeholder_reason_claims_plain_problem(self) -> None:
        # 占位 "1" 与旧版字面 "疑似错误" 均不附原因
        for reason in ("1", "疑似错误"):
            with self.subTest(reason=reason):
                trans = _trans(1)
                trans.suspected_error = reason
                find_problems([trans], _FakePjConfig())
                self.assertEqual(trans.problem, "疑似错误")

    def test_reason_ascii_comma_normalized(self) -> None:
        # reason 中的 ASCII 逗号归一为全角，避免破坏 problem 的逗号分隔口径
        trans = _trans(1)
        trans.suspected_error = "错译,漏译"
        find_problems([trans], _FakePjConfig())
        self.assertEqual(trans.problem, "疑似错误：错译，漏译")

    def test_non_string_suspected_error_tolerated(self) -> None:
        # 手改缓存可能写入 null/数字：str 收敛不崩溃，非 str 沿用"非空即标记"只标纯类型名
        for raw in (None, 3):
            with self.subTest(raw=raw):
                trans = _trans(1)
                trans.suspected_error = raw
                find_problems([trans], _FakePjConfig())
                self.assertEqual(trans.problem, "疑似错误")

    def test_no_suspected_error_no_problem(self) -> None:
        trans = _trans(1)
        trans.suspected_error = ""
        find_problems([trans], _FakePjConfig())
        self.assertEqual(trans.problem, "")


class BatchTranslateGuardTests(unittest.TestCase):
    def test_disabled_skips_and_keeps_old_mark(self) -> None:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        obj._disabled_reason = "主翻译令牌池无可用 token"
        trans = _trans(1)
        trans.suspected_error = "旧标记"
        trans_list = [trans]
        with patch.object(ForSemCheck, "_call_llm", new=AsyncMock()) as mock_llm:
            result = asyncio.run(
                obj.batch_translate("f.json", "cache.json", trans_list, 100)
            )
        mock_llm.assert_not_awaited()  # 降级不发任何请求
        self.assertIs(result, trans_list)  # 降级直接返回原列表
        self.assertEqual(trans.suspected_error, "旧标记")  # 降级不清理旧标记

    def test_enabled_clears_old_marks_and_runs_single_round(self) -> None:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        obj._disabled_reason = ""
        obj.pj_config = _FakePjConfig()
        trans_list = [_trans(1), _trans(2)]
        trans_list[0].suspected_error = "旧标记1"
        trans_list[1].suspected_error = "旧标记2"
        with (
            patch.object(
                ForSemCheck, "_filter_target_translations", return_value=[]
            ),
            patch.object(ForSemCheck, "_call_llm", new=AsyncMock()) as mock_llm,
        ):
            result = asyncio.run(
                obj.batch_translate("f.json", "cache.json", trans_list, 100)
            )
        mock_llm.assert_not_awaited()  # 无可检测句子，不发请求
        self.assertIs(result, trans_list)
        self.assertEqual(trans_list[0].suspected_error, "")  # 幂等：清旧
        self.assertEqual(trans_list[1].suspected_error, "")


class SemcheckPromptInjectionTests(unittest.TestCase):
    """验证单轮 user 提示词：注入任务说明、批次 input 与可选文件级元数据，不注入其它内容。"""

    def _make_obj(self) -> ForSemCheck:
        obj = object.__new__(ForSemCheck)
        obj.trans_prompt = FORGAL_JSON_SEMCHECK_PROMPT
        obj.target_lang = "Simplified_Chinese"
        return obj

    def test_injects_only_task_and_input(self) -> None:
        obj = self._make_obj()
        prompt = obj._build_detect_user_content(input_src='#01|{"id":1}')
        self.assertIn("### 任务", prompt)  # 任务说明注入
        self.assertIn("#01|{\"id\":1}", prompt)  # input 注入
        self.assertIn("Simplified_Chinese", prompt)  # 目标语言占位符已替换

    def test_no_glossary_or_batch_or_metadata(self) -> None:
        obj = self._make_obj()
        prompt = obj._build_detect_user_content(input_src='#01|{"id":1}')
        self.assertNotIn("[Glossary]", prompt)
        self.assertNotIn("[translation_guideline]", prompt)
        self.assertNotIn("[global_prompt]", prompt)
        self.assertNotIn("[plot_metadata]", prompt)
        self.assertNotIn("[history_result]", prompt)
        self.assertNotIn("<batch_metadata>", prompt)
        self.assertNotIn("<translation_guidelines>", prompt)
        self.assertNotIn("<glossary>", prompt)
        self.assertNotIn("[TargetLang]", prompt)  # 已替换
        self.assertNotIn("[Input]", prompt)  # 已替换

    def test_metadata_block_injected_after_task(self) -> None:
        obj = self._make_obj()
        metadata_block = (
            "\n<plot_metadata>\n"
            "id: 01_05_事前準備.txt.json\n"
            "角色: 創、華恋、凛音\n"
            "剧情: 众人入住 cosplay 度假岛 VIP 栋\n"
            "标签: 日常、H\n"
            "</plot_metadata>\n"
        )
        prompt = obj._build_detect_user_content(
            input_src='#01|{"id":1}', metadata_block=metadata_block
        )
        # 缓存头口径：固定的任务说明在最前，动态元数据块在其后、input 之前
        self.assertGreater(prompt.index("<plot_metadata>"), prompt.index("### 任务"))
        self.assertLess(prompt.index("<plot_metadata>"), prompt.index("<input>"))
        self.assertIn("角色: 創、華恋、凛音", prompt)
        self.assertIn("剧情: 众人入住 cosplay 度假岛 VIP 栋", prompt)
        # 占位符仍被正确替换
        self.assertIn("#01|{\"id\":1}", prompt)
        self.assertNotIn("[TargetLang]", prompt)
        self.assertNotIn("[Input]", prompt)

    def test_metadata_block_empty_keeps_old_behavior(self) -> None:
        obj = self._make_obj()
        prompt = obj._build_detect_user_content(
            input_src='#01|{"id":1}', metadata_block=""
        )
        # 模板文字本身含 <plot_metadata> 字样，断言实际元数据内容不出现即可
        self.assertNotIn("角色: ", prompt)
        self.assertNotIn("剧情: ", prompt)
        self.assertIn("### 任务", prompt)


class CacheSerializationTests(unittest.TestCase):
    def test_suspected_error_written_to_cache_obj(self) -> None:
        trans = _trans(1)
        trans.suspected_error = "译文串行"
        cache_obj = _build_cache_obj(trans, post_save=True)
        self.assertEqual(cache_obj["suspected_error"], "译文串行")

    def test_empty_suspected_error_not_written(self) -> None:
        trans = _trans(1)
        trans.suspected_error = ""
        cache_obj = _build_cache_obj(trans, post_save=True)
        self.assertNotIn("suspected_error", cache_obj)


class _FakeBatchConfig:
    """语义检测分批配置替身：可控 getKey 返回值，active_workers=1 触发输入日志。"""

    def __init__(self, values: dict) -> None:
        self._values = values

    active_workers = 1

    def getKey(self, key: str):
        return self._values.get(key)


class SemcheckBatchSplitTests(unittest.TestCase):
    """验证 batch_translate 按 numPerRequestSemCheck 分批发送，且优先于改进轮批次。"""

    def _run_split(self, values: dict, num_arg: int = 20, total: int = 5) -> list:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        obj._disabled_reason = ""
        obj.pj_config = _FakeBatchConfig(values)
        obj.system_prompt = "system"
        obj.trans_prompt = FORGAL_JSON_SEMCHECK_PROMPT
        obj.target_lang = "Simplified_Chinese"
        obj.eng_type = "ForSemCheck"
        obj._resolve_batch_metadata = Mock(return_value=None)
        obj._resolve_file_metadata = Mock(return_value=None)
        obj._format_file_metadata_block = Mock(return_value="")
        calls = []

        async def fake_llm(messages, filename, idx_tip, cb):
            calls.append(messages)
            return "", None

        obj._call_llm = fake_llm
        targets = [_trans(i) for i in range(1, total + 1)]
        with patch.object(
            ForSemCheck, "_filter_target_translations", return_value=targets
        ):
            asyncio.run(obj.batch_translate("f.json", "c.json", targets, num_arg))
        sizes = []
        for m in calls:
            user = m[1]["content"]
            in_input = False
            n = 0
            for line in user.splitlines():
                if line.strip().startswith("<input>"):
                    in_input = True
                    continue
                if line.strip().startswith("</input>"):
                    in_input = False
                    continue
                if in_input and re.match(r"^[A-Za-z0-9]{3}\|", line.strip()):
                    n += 1
            sizes.append(n)
        return sizes

    def test_semcheck_batch_preferred_over_better(self) -> None:
        # numPerRequestSemCheck=2 优先，5 句分成 2,2,1
        sizes = self._run_split(
            {"gpt.numPerRequestSemCheck": 2, "gpt.numPerRequestBetter": 100}
        )
        self.assertEqual(sizes, [2, 2, 1])

    def test_falls_back_to_numPerRequestBetter(self) -> None:
        # 未配置 semCheck 时回退 numPerRequestBetter=2
        sizes = self._run_split({"gpt.numPerRequestBetter": 2})
        self.assertEqual(sizes, [2, 2, 1])

    def test_falls_back_to_argument_when_any_unset(self) -> None:
        # 两者均未配置时回退实参 num_arg=2
        sizes = self._run_split({}, num_arg=2)
        self.assertEqual(sizes, [2, 2, 1])


class SemcheckEmptyBlockTests(unittest.IsolatedAsyncioTestCase):
    """模型输出空代码块（无命中）是语义检测的正常结果，不得记录运行时错误。"""

    def _make_obj(self, llm_resp: str) -> ForSemCheck:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        obj._disabled_reason = ""
        obj.pj_config = _FakeBatchConfig({})
        obj.system_prompt = "system"
        obj.trans_prompt = FORGAL_JSON_SEMCHECK_PROMPT
        obj.target_lang = "Simplified_Chinese"
        obj.eng_type = "ForSemCheck"
        obj._recorded_errors = []
        obj._resolve_file_metadata = Mock(return_value=None)
        obj._format_file_metadata_block = Mock(return_value="")

        def fake_record(filename, idx_tip, message, model):
            obj._recorded_errors.append((filename, idx_tip, message, model))

        obj._record_round_runtime_error = fake_record

        async def fake_llm(messages, filename, idx_tip, cb):
            return llm_resp, None

        obj._call_llm = fake_llm
        return obj

    async def _run(self, llm_resp: str) -> list:
        obj = self._make_obj(llm_resp)
        targets = [_trans(i) for i in range(1, 3)]
        with patch.object(
            ForSemCheck, "_filter_target_translations", return_value=targets
        ):
            await obj.batch_translate("f.json", "c.json", targets, 20)
        return obj._recorded_errors

    async def test_empty_code_block_not_recorded_as_error(self) -> None:
        # 规范空块 / 残缺空块 / 同行空块：均代表「无命中」，正常，不告警
        for resp in ('```jsonline\n\n```', '```jsonline\n```', '```jsonline ```'):
            with self.subTest(resp=resp):
                self.assertEqual(await self._run(resp), [])

    async def test_failed_llm_call_still_recorded(self) -> None:
        # LLM 调用失败仍应记录（与空代码块区分）
        obj = self._make_obj("")

        async def failing_llm(messages, filename, idx_tip, cb):
            raise RuntimeError("boom")

        obj._call_llm = failing_llm
        targets = [_trans(i) for i in range(1, 3)]
        with patch.object(
            ForSemCheck, "_filter_target_translations", return_value=targets
        ):
            await obj.batch_translate("f.json", "c.json", targets, 20)
        self.assertEqual(len(obj._recorded_errors), 1)
        self.assertIn("boom", obj._recorded_errors[0][2])


class SemcheckEchoDetectTests(unittest.TestCase):
    """_is_echo_response（基类实现）：整批回显（复制输入全部标错）判定阈值。"""

    def _make_echo_obj(self) -> ForSemCheck:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        return obj

    def test_full_echo_detected(self) -> None:
        obj = self._make_echo_obj()
        self.assertTrue(obj._is_echo_response(40, 40))

    def test_ratio_at_threshold_detected(self) -> None:
        obj = self._make_echo_obj()
        self.assertTrue(obj._is_echo_response(24, 40))  # ForSemCheck 阈值 60% 触发

    def test_below_threshold_kept(self) -> None:
        obj = self._make_echo_obj()
        self.assertFalse(obj._is_echo_response(23, 40))  # 57.5% 不触发

    def test_high_ratio_still_detected(self) -> None:
        # 90% 命中在 60% 阈值下同样触发（回归：阈值由 0.9 调低后高命中仍判定回显）
        obj = self._make_echo_obj()
        self.assertTrue(obj._is_echo_response(36, 40))
        self.assertTrue(obj._is_echo_response(40, 40))

    def test_small_batch_exempt(self) -> None:
        obj = self._make_echo_obj()
        # 命中数不足 _echo_min_hits：小批全命中不判定，避免误杀密集问题句
        self.assertFalse(obj._is_echo_response(3, 3))
        self.assertFalse(obj._is_echo_response(4, 5))

    def test_low_ratio_kept(self) -> None:
        obj = self._make_echo_obj()
        self.assertFalse(obj._is_echo_response(10, 40))  # 25% 正常范围

    def test_threshold_attribute_effective(self) -> None:
        # 回归：阈值必须读类属性（子类可覆盖），而非硬编码
        obj = self._make_echo_obj()
        obj._echo_hit_ratio = 1.0
        self.assertTrue(obj._is_echo_response(40, 40))  # 100% 仍触发
        self.assertFalse(obj._is_echo_response(36, 40))  # 90% 不再触发
        obj._echo_hit_ratio = 0.5
        self.assertTrue(obj._is_echo_response(20, 40))  # 50% 触发


class SemcheckEchoBatchTests(unittest.IsolatedAsyncioTestCase):
    """模型整批回显时：丢弃本批标记、追加纠正提示重试一次；仍回显则告警。"""

    def _make_obj(self, llm_responses: list) -> ForSemCheck:
        obj = object.__new__(ForSemCheck)
        obj._log_tag = "[语义检测]"
        obj._disabled_reason = ""
        obj.pj_config = _FakeBatchConfig({})
        obj.system_prompt = "system"
        obj.trans_prompt = FORGAL_JSON_SEMCHECK_PROMPT
        obj.target_lang = "Simplified_Chinese"
        obj.eng_type = "ForSemCheck"
        obj._recorded_errors = []
        obj._llm_calls = []
        obj._resolve_file_metadata = Mock(return_value=None)
        obj._format_file_metadata_block = Mock(return_value="")

        def fake_record(filename, idx_tip, message, model):
            obj._recorded_errors.append((filename, idx_tip, message, model))

        obj._record_round_runtime_error = fake_record

        async def fake_llm(messages, filename, idx_tip, cb):
            obj._llm_calls.append(messages)
            resp = llm_responses[min(len(obj._llm_calls) - 1, len(llm_responses) - 1)]
            return resp, None

        obj._call_llm = fake_llm
        return obj

    async def _run(self, llm_responses: list, total: int = 40) -> ForSemCheck:
        obj = self._make_obj(llm_responses)
        targets = [_trans(i) for i in range(1, total + 1)]
        with patch.object(
            ForSemCheck, "_filter_target_translations", return_value=targets
        ):
            await obj.batch_translate("f.json", "c.json", targets, 40)
        obj._targets = targets
        return obj

    @staticmethod
    def _echo_resp(total: int = 40) -> str:
        # 无锚点行（锚点校验跳过），命中率达阈值触发整批回显判定
        return "\n".join(
            f'{{"id": {i}, "reason": "疑似错误"}}' for i in range(1, total + 1)
        )

    async def test_echo_then_success_keeps_nothing_and_no_error(self) -> None:
        # 第一次回显 → 追加纠正提示重试 → 第二次空块：标记全空、无错误记录、调用 2 次
        obj = await self._run([self._echo_resp(), "```jsonline\n\n```"])
        self.assertTrue(all(t.suspected_error == "" for t in obj._targets))
        self.assertEqual(obj._recorded_errors, [])
        self.assertEqual(len(obj._llm_calls), 2)
        self.assertIn("整批回显", obj._llm_calls[1][-1]["content"])

    async def test_echo_then_echo_discards_and_warns(self) -> None:
        # 两次都回显：标记全部丢弃、记录 1 条告警、调用 2 次
        obj = await self._run([self._echo_resp(), self._echo_resp()])
        self.assertTrue(all(t.suspected_error == "" for t in obj._targets))
        self.assertEqual(len(obj._recorded_errors), 1)
        self.assertIn("重试后仍异常", obj._recorded_errors[0][2])
        self.assertEqual(len(obj._llm_calls), 2)

    async def test_partial_hits_kept(self) -> None:
        # 正常批次（少量命中）：标记保留，不重试不告警；reason 为具体差异说明
        resp = '\n{"id": 2, "reason": "人名错译"}\n{"id": 5, "reason": "译文串行"}'
        obj = await self._run([resp])
        self.assertEqual(obj._targets[1].suspected_error, "人名错译")  # id 2
        self.assertEqual(obj._targets[4].suspected_error, "译文串行")  # id 5
        self.assertEqual(obj._targets[0].suspected_error, "")  # id 1 未命中
        self.assertEqual(obj._recorded_errors, [])
        self.assertEqual(len(obj._llm_calls), 1)


if __name__ == "__main__":
    unittest.main()
