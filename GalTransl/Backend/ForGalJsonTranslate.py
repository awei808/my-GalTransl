from __future__ import annotations

import json
import asyncio
import re
from random import choice
from typing import Any, Optional, List, Set, Tuple

from GalTransl.COpenAI import COpenAITokenPool
from GalTransl.ConfigHelper import CProxyPool, CProjectConfig
from GalTransl import LOGGER
from GalTransl.CSentense import CSentense, CTransList
from GalTransl.Dictionary import CGptDict, DictWordMatcher
from GalTransl.Utils import fix_quotes
from GalTransl.Backend.Prompts import (
    FORTRANS_SYSTEM,
    FORGAL_JSON_TRANS_PROMPT,
    FORGAL_JSON_TRANS_PROMPT_SINGLE,
    H_WORDS_LIST,
    H_BATCH_GUIDE,
    H_INTIMATE_GUIDE,
    H_TENSION_GUIDE,
    H_BATCH_FORBIDDEN,
    NORMAL_BATCH_GUIDE,
    FAILED_MARKERS,
)
from GalTransl.Backend.BaseTranslate import BaseTranslate
from GalTransl.Backend.BaseEngine import register_engine
from GalTransl.Backend.Conversation import MultiRoundChatMixin
from GalTransl.Backend.metadata import (
    FileMetaData,
    BatchMetadata,
    format_file_metadata_block,
    load_file_metadata_map,
    load_batch_metadata_map,
)
from GalTransl.Backend.utils import (
    DEFAULT_H_THRESHOLDS,
    coerce_bool,
    coerce_h_value,
    detect_batch_line_break_symbol,
    encode_line_breaks_for_prompt,
    is_h_value,
    parse_interval,
    preprocess_jsonline_response,
    resolve_h_thresholds,
    metadata_key_candidates,
    strip_chunk_suffix,
)
from GalTransl.server_runtime import WORKER_ID_CTX, set_live_snippets
from GalTransl.Service import JobCancelledError


"""ForGalJsonTranslate - 基于 JSON-line 格式的视觉小说脚本翻译后端

对话模式（gpt.chatMode）：
- multi（默认）：多轮对话（multi-round chat）模式对接 API，每次 API 调用都会把完整的
  messages 历史（system + 之前各轮 user/assistant）一并发出，由模型自行维持上下文。
- single：单轮模式，每批请求独立完整（全量提示词 + 元数据 + 术语表），已译上下文按
  gpt.restoreContextMode 注入 [history_result]（none=不注入 / lines=contextNum 句 /
  batches=contextBatches 批）；无会话状态，token 消耗更高。

数据流程（类内方法亦按此顺序排列）：
1. 输入内容处理、拼接
2. 提示词拼接
3. 传递提示词和输入内容至 API
4. 返回结果解析和处理

多轮对话的关键约定：
  - 第一轮对话：在 user 消息中写入「翻译提示词 + 剧情元数据(FileMetaData) + 本批待译句子」。
  - 后续轮次：无需再重复翻译提示词与剧情元数据，只发送「待翻译句子（带 sig 的 jsonline）」。
  - 历史译文由多轮对话本身携带，不再通过 [history_result] 注入。
"""


# H 禁用词注入的词数上限默认值（可经 internals.hForbiddenWords.limit 配置）
_H_FORBIDDEN_DEFAULT_LIMIT = 20


def _strip_leading_lookaround(text: str) -> str:
    """若 text 以环视断言开头则整体剥离，返回其后内容；否则原样返回。

    断言形如 (?<!...)/(?<=...)/(?!...)/(?=...)，内部可能再含括号，
    故按括号配对扫描而非非贪婪正则（后者会被断言内的 ')' 提前截断）。
    字符组 [...] 内的 ')' 是字面量，须跳过不计配对。
    """
    if not text.startswith("(?") or len(text) < 3 or text[2] not in "<!=":
        return text
    depth = 0
    in_class = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":  # 转义字符跳过下一字符，避免 \[ \] 误判
            index += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
        elif char == "[":
            in_class = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[index + 1:]
        index += 1
    return text


def _strip_trailing_lookaround(text: str) -> str:
    """若 text 以环视断言结尾则整体剥离，返回其前内容；否则原样返回。"""
    if not text.endswith(")"):
        return text
    depth = 0
    in_class = False
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if in_class:
            if char == "[":
                in_class = False
            continue
        if char == "]":
            in_class = True
        elif char == "(":
            depth -= 1
            if depth == 0:
                segment = text[index:]
                if segment.startswith("(?") and len(segment) > 2 and segment[2] in "<!=":
                    return text[:index]
                return text
        elif char == ")":
            depth += 1
    return text


def _literal_core(pattern: str) -> str:
    """从检测正则中提取字面核心：剥离首尾环视断言后返回剩余模式。

    供提示词注入使用——环视正则（如 (?<![催紧])逼(?![近真...])）仅用于精确检测，
    注入 `逼` 这类字面核心可避免提示词出现正则噪音。
    对不含环视的模式（普通词、^あ+$ 等）是恒等变换，故旧口径行为不变。
    """
    core = pattern.strip()
    while True:  # 两侧各可有多层嵌套断言；无进展即终止（不依赖次数上限）
        before = core
        core = _strip_trailing_lookaround(_strip_leading_lookaround(core)).strip()
        if core == before:
            break
    return core


def _h_word_text(word: object) -> str:
    """取检测词的显示文本：DictWordMatcher 取 .word，普通 str 原样（兼容旧 list[str] 口径）。

    正则词条再经 _literal_core 提取字面核心，使提示词展示「逼」而非环视正则全文。
    """
    if isinstance(word, DictWordMatcher):
        return _literal_core(word.word) if word.is_regex else word.word
    return str(word)


def _h_level(
    h_val: float, thresholds: Optional[Tuple[float, float, float]] = None
) -> str:
    """按 h 强度把区间归类到档位（左闭右开）。

    默认阈值下： [0,0.25) normal / [0.25,0.5) tension / [0.5,0.75) intimate /
    [0.75,1] explicit。thresholds 为 (tension, intimate, explicit) 三点 0-1 阈值，
    不传时用 DEFAULT_H_THRESHOLDS（旧行为不变）。入参应为 coerce_h_value 归一
    后的 0-1 浮点。
    """
    tension, intimate, explicit = thresholds or DEFAULT_H_THRESHOLDS
    if h_val >= explicit:
        return "explicit"
    if h_val >= intimate:
        return "intimate"
    if h_val >= tension:
        return "tension"
    return "normal"


@register_engine("ForGal-json-translate")
class ForGalJsonTranslate(MultiRoundChatMixin, BaseTranslate):
    """
    ForGalJsonTranslate - 基于 JSON-line 格式的视觉小说脚本翻译后端

    核心流程：
    1. 将 CTransList 中的每个 CSentense 编码为 "3位随机签名|JSON对象" 的 jsonline 行
    2. 多轮模式：第一轮对话把 jsonline + 翻译提示词 + 剧情元数据(FileMetaData) 写入 user
       消息，后续轮次仅发送 jsonline，借助多轮上下文保持前后一致；
       单轮模式（gpt.chatMode=single）：每批请求独立携带完整提示词，已译上下文经
       [history_result] 注入
    3. 解析 LLM 返回的 jsonline 结果，校验签名/id/字段完整性
    4. 将翻译结果写回 CSentense.pre_dst

    继承 BaseTranslate（客户端构建、API 调用、缓存读写、动态句数调节等翻译流水线
    通用逻辑），并混入 MultiRoundChatMixin（多轮对话状态管理，与翻译流程解耦）。
    """

    # 用于生成 jsonline 签名的字符集，每个句子分配 3 位随机签名用于防串行校验
    _SIGCHARS = "abcdefghijklmnopqrstuvwxyz0123456789"

    # 1. 输入内容处理、拼接

    def _encode_sig_jsonline(self, sig: str, obj: dict) -> str:
        """
        将句子对象编码为带签名的 jsonline 格式

        格式："{sig}|{json}"
        例如："a1b|{\"id\":0,\"name\":\"小明\",\"src\":\"こんにちは\"}"

        Args:
            sig: 3位随机签名，用于后续防串行校验
            obj: 待编码的句子对象，包含 id/name/src 等字段

        Returns:
            编码后的 jsonline 行
        """
        return f"{sig}|" + json.dumps(obj, ensure_ascii=False)

    @staticmethod
    def _issue_reason_of(tran: CSentense, attr: str) -> str:
        """读取第一轮判定原因文本：非 str 收敛为空串，占位哨兵（无原因）返回空串。

        口径与 Problem.py 认领分支一致（""/"1"/"疑似错误"/"节奏冗长"/"中文不顺"
        均视为无原因，后三者是各检测类型名本身的占位写法），供复核轮注入 problem
        字段与注入句数统计共用。
        """
        raw = getattr(tran, attr, "")
        text = str(raw).strip() if isinstance(raw, str) else ""
        return "" if text in ("1", "疑似错误", "节奏冗长", "中文不顺") else text

    def _build_input_jsonlines(
        self,
        trans_list: CTransList,
        proofread: bool,
        filename: str,
        problem_types: Optional[list] = None,
        include_src: bool = True,
        extra_problem_attr: str = "",
    ) -> tuple:
        """
        输入内容处理与拼接（流程第 1 步）。

        遍历待译句子，完成：
          - 取说话人并清洗（去除换行/制表符，避免破坏 jsonline）
          - 整批统一判定换行符（模块级 detect_line_break_symbol，仅一次）
          - 将 \\t → [t]、换行符 → <br>（LLM 友好格式，避免与 jsonline 冲突）
          - 为每句生成唯一 3 位签名 sig（防串行校验）
          - 翻译模式构建 {id,name,src}；校对模式额外携带 dst
          - problem_types 非 None 时可选注入 problem（译文问题，供改进轮参考）
          - extra_problem_attr 非空时注入第一轮判定原因到 problem 键（供复核轮参考）
          - include_src=False 时校对模式仅注入 dst（不注入原文），供纯译文修复
            （如换行位置修复）使用，避免模型回显/依赖原文
          - 无说话人时删除 name 字段（表示旁白/独白）
        最终将所有 jsonline 行拼接为待译输入文本。

        Args:
            trans_list: 本批评句
            proofread: 是否校对模式
            filename: 文件名（预留，当前用于潜在扩展）
            problem_types: 允许注入的译文问题类型白名单（CProblemType 或其中文名）；
                None=不注入；空列表=注入全部；非空=仅注入白名单内类型。
            include_src: 校对模式下是否注入 src 原文；默认 True（保持既有行为）。
                设为 False 时只注入 dst（当前译文），供换行位置修复等纯译文任务使用。
            extra_problem_attr: 复核轮注入第一轮原因的句属性名（如 suspected_error /
                tone_issue）；空串=不注入。占位哨兵与非 str 视为无原因，不注入；
                与 problem_types 同传时本参数写入在后（覆盖 problem 键）。

        Returns:
            (input_list, sig_list, n_symbol, input_src)
            - input_list: 各行 "sig|{...}" 字符串列表
            - sig_list: 与 input_list 一一对应的签名列表
            - n_symbol: 整批统一检测到的换行符标记（"" 表示无）
            - input_src: 拼接后的待译输入文本
        """
        input_list: List[str] = []
        sig_list: List[str] = []

        # 整批仅判定一次换行符，逐句取首命中（不能用 join——分隔符会混入检测串）
        n_symbol = detect_batch_line_break_symbol(
            [trans.post_src for trans in trans_list]
        )

        for trans in trans_list:
            # 获取说话人名称，去除换行和制表符，避免破坏 jsonline 格式
            speaker_name = trans.get_speaker_name()
            speaker = speaker_name if speaker_name else "null"
            speaker = (
                speaker.replace("\r\n", "").replace("\t", "").replace("\n", "")
            )
            src_text = trans.post_src

            # 提示词交换格式：制表符→[t]、换行→<br>（统一入口，与回显判定同口径）
            src_text = encode_line_breaks_for_prompt(src_text, n_symbol)

            # 生成唯一的 3 位随机签名，用于后续防串行校验
            while True:
                sig = "".join(choice(self._SIGCHARS) for _ in range(3))
                if sig not in sig_list:
                    break
            sig_list.append(sig)

            # 根据模式构建 JSON 对象
            if not proofread:
                # 翻译模式：仅包含 id/name/src
                tmp_obj = {
                    "id": trans.index,
                    "name": speaker,
                    "src": src_text,
                }
            else:
                # 校对模式：额外携带 dst（已有译文），让 LLM 在已有基础上校对。
                # 取值与历史渲染/问题检测同口径（proofread_zh 优先，空则回退 pre_dst）
                dst_text = trans.proofread_zh or trans.pre_dst
                # dst 取自缓存，换行恒为真实 \n；用与 src 同一个编码入口（制表符→[t]、
                # 真实换行/占位符变体→<br>、旧缓存字面符号→<br>），保证同一行两侧口径一致
                dst_text = encode_line_breaks_for_prompt(dst_text, n_symbol)
                if include_src:
                    tmp_obj = {
                        "id": trans.index,
                        "name": speaker,
                        "src": src_text,
                        "dst": dst_text,
                    }
                else:
                    # 纯译文任务（如换行位置修复）：仅注入 dst，不注入原文 src，
                    # 避免模型回显原文或依赖原文做无关重译
                    tmp_obj = {
                        "id": trans.index,
                        "name": speaker,
                        "dst": dst_text,
                    }

            # 可选注入译文问题（problem）：供改进轮评估参考；翻译轮不传 problem_types 不生效
            if problem_types is not None:
                if problem_types:
                    problem_str = self._filter_problem_by_types(
                        getattr(trans, "problem", ""), problem_types
                    )
                else:
                    # 空白名单=注入全部已检测问题
                    problem_str = getattr(trans, "problem", "")
                if problem_str:
                    tmp_obj["problem"] = problem_str

            # 复核轮注入第一轮具体原因（extra_problem_attr 指向 suspected_error /
            # tone_issue / verbose_issue），占位哨兵（"1"/类型名占位）与非 str 视为无原因不注入
            if extra_problem_attr:
                issue_text = self._issue_reason_of(trans, extra_problem_attr)
                if issue_text:
                    tmp_obj["problem"] = issue_text

            # 无说话人时删除 name 字段，表示旁白/独白
            if tmp_obj["name"] == "null":
                del tmp_obj["name"]

            input_list.append(self._encode_sig_jsonline(sig, tmp_obj))

        # 拼接所有 jsonline 行为最终输入文本
        input_src = "\n".join(input_list)
        return input_list, sig_list, n_symbol, input_src

    @staticmethod
    def _filter_problem_by_types(problem: str, problem_types: list) -> str:
        """按类型白名单过滤 problem 字符串，保留「类型名：描述」原文。

        类型匹配为精确匹配：项 == 类型名 或以「类型名：」开头，
        避免「比日文长」误匹配「比日文长严格」。对 find_problems 生成的
        文本前缀与枚举名不一致的类别（标点错漏/语言不通/字典使用）做别名兜底。

        Args:
            problem: 原始 problem 字符串（如 "残留日文：xx, 独白男他"）。
            problem_types: 允许的类型（CProblemType 成员或其 name 字符串）。

        Returns:
            str: 过滤后的问题串；无匹配返回空串。
        """
        if not problem:
            return ""
        # find_problems 生成文本与枚举名不一致的类别 -> 文本前缀别名
        # 前提：problem_types 必须经 CProblemType[name] 枚举规范化（配置串直传
        # 原始字符串时 alias 匹配不成立）。value 为该类型的旧文本前缀。
        type_aliases = {
            "标点错漏": ("本无", "本有"),
            "语言不通": ("语言不通-非GBK",),
            "字典使用": ("未使用",),
            "用词不当": ("h场景用词不当",),
            "单句过长": ("长句丢失换行",),
        }
        allowed = {
            (t.name if hasattr(t, "name") else str(t)).strip() for t in problem_types
        }
        kept = []
        for item in problem.split(","):
            item = item.strip()
            if not item:
                continue
            type_name = item.split("：", 1)[0].strip()
            if type_name in allowed:
                kept.append(item)
                continue
            if any(
                alias in type_name
                for tname in allowed
                for alias in type_aliases.get(tname, ())
            ):
                kept.append(item)
        return ", ".join(kept)

    # 2. 提示词拼接

    def _format_file_metadata_block(self, metadata: FileMetaData) -> str:
        """将剧情元数据格式化为提示词附加段落（第一轮对话中使用）。

        实现收口在 metadata.format_file_metadata_block（与 ForBatchMetaData
        共用同一 <plot_metadata> 形态），本方法保留为翻译轮入口。

        Args:
            metadata: 剧情元数据对象（属性：id/角色/服装/剧情/标签）

        Returns:
            追加在翻译提示词之后的剧情元数据文本块
        """
        return format_file_metadata_block(metadata)

    def _build_round_user_content(
        self,
        conv: list,
        input_src: str,
        gptdict: str,
        filename: str,
        is_first_round: bool,
        batch_metadata_block: str = "",
    ) -> str:
        """
        提示词拼接（流程第 2 步）。

        第一轮对话：构建完整翻译提示词（替换 [Input]/[Glossary]/[translation_guideline]），
          剧情元数据(FileMetaData) 段通过模板中的 [plot_metadata] 占位符注入，
          批次级元数据(BatchMetadata) 段通过 [batch_metadata] 占位符注入，
          均位于 [translation_guideline] 之后、history/glossary 占位符之前；
        后续轮次：返回待译 jsonline，并附上本批次按需生成的术语表(gptdict) 短块，
          复用多轮上下文的同时保证每批都能看到本批出现的专有名词/人设解释。
        多轮模式下历史由对话本身携带，[history_result] 注入 NO_HISTORY_PLACEHOLDER。

        Args:
            conv: 该文件的对话历史（已由调用方获取，用于一致性校验）
            input_src: 拼接后的待译 jsonline 文本
            gptdict: 术语表
            filename: 文件名
            is_first_round: 是否为第一轮对话
            batch_metadata_block: 已格式化的批次级元数据段（由 translate 依本批
                全局行号区间预先解析生成；无相交区间时为空串）

        Returns:
            本轮要发送的 user 消息内容
        """
        if is_first_round:
            # 第一轮：构建完整翻译提示词（含 [Input]/[Glossary]/[translation_guideline] 替换）
            # 剧情元数据经模板 [plot_metadata] 占位符注入，位于翻译规范之后、[Input] 之前。
            metadata = self._resolve_file_metadata(filename)
            metadata_block = (
                self._format_file_metadata_block(metadata)
                if metadata is not None
                else ""
            )
            # 全局提示词（GlobalPrompt）：仅在首轮注入（路线剧情 + 带标注的全量 GlobalPrompt）
            global_prompt_block = self._format_global_prompt_block(filename)
            prompt_req = self._build_prompt_request(
                input_src,
                gptdict,
                plot_metadata=metadata_block,
                batch_metadata=batch_metadata_block,
                global_prompt=global_prompt_block,
            )
            # 多轮模式下历史由对话本身携带，[history_result] 注入占位文本
            prompt_req = self._apply_history_result(prompt_req, filename)
            user_content = prompt_req
        else:
            # 后续轮次：复用多轮上下文；本批注入本批涉及的剧情区间指导 + 术语表，再发待译句子
            # 两块均受 internals.promptBlocks 开关控制（默认开启，与旧版一致）
            block_toggles = self._prompt_block_toggles()
            parts = []
            if batch_metadata_block and block_toggles["batchMetadata"]:
                parts.append(batch_metadata_block)
            if gptdict and block_toggles["glossary"]:
                parts.append(gptdict + "\n以下是本批次待翻译内容：")
            parts.append(input_src)
            user_content = "\n".join(parts)
        LOGGER.debug(
            f"[{filename}] {'首轮' if is_first_round else '续轮'}翻译 | "
            f"backend={self.eng_type} | "
            f"guideline={self.pj_config.getKey('gpt.translation_guideline') or '-'} | "
            f"global={'✓' if self._global_prompt else '✗'} | "
            f"filemeta={'✓' if self._resolve_file_metadata(filename) is not None else '✗'} | "
            f"batchmeta={'✓' if self._resolve_batch_metadata(filename) is not None else '✗'} | "
            f"sentences={len(conv) if is_first_round else input_src.count(chr(10))+1} | "
            f"gptdict={'✗' if not gptdict else f'{gptdict.count(chr(124))}条'}"
        )
        return user_content

    def _build_single_round_user_content(
        self,
        trans_list: CTransList,
        input_src: str,
        gptdict: str,
        filename: str,
        batch_metadata_block: str = "",
    ) -> str:
        """单轮模式：构建独立完整的 user 提示词（每个请求都携带全部上下文）。

        与多轮首轮的差异仅在历史来源：多轮由对话历史携带，单轮按 restoreContextMode
        经 restore_context 注入 [history_result]（lines=contextNum 句 /
        batches=contextBatches 批，none=占位文本）。文件级/批次级元数据、
        全局提示词、术语表每个请求都注入。

        Args:
            trans_list: 本批评句（restore_context 据其向前回溯已译句）
            input_src: 拼接后的待译 jsonline 文本
            gptdict: 术语表
            filename: 文件名
            batch_metadata_block: 已格式化的批次级元数据段

        Returns:
            本次要发送的 user 消息内容
        """
        if self.restore_context_mode == "none":
            self.last_translations[filename] = ""
        else:
            # lines=固定 contextNum 句；batches=批数×本批句数（末批自动缩小、成比例）
            history_limit = (
                self.contextNum
                if self.restore_context_mode == "lines"
                else self.contextBatches * len(trans_list)
            )
            self.restore_context(trans_list, history_limit, filename)

        metadata = self._resolve_file_metadata(filename)
        metadata_block = (
            self._format_file_metadata_block(metadata)
            if metadata is not None
            else ""
        )
        global_prompt_block = self._format_global_prompt_block(filename)
        prompt_req = self._build_prompt_request(
            input_src,
            gptdict,
            plot_metadata=metadata_block,
            batch_metadata=batch_metadata_block,
            global_prompt=global_prompt_block,
        )
        prompt_req = self._apply_history_result(prompt_req, filename)
        # 自定义模板没有 [history_result] 占位符时历史无法注入：警告一次，避免静默丢上下文
        if (
            not self._history_placeholder_warned
            and self.last_translations.get(filename)
            and "history_result" not in self.trans_prompt
        ):
            self._history_placeholder_warned = True
            LOGGER.warning(
                f"[翻译后端][{filename}]当前提示词模板不含 [history_result] 占位符，"
                f"单轮模式的上下文历史无法注入（请检查模板或关闭 gpt.restoreContextMode）"
            )
        history_text = self.last_translations.get(filename, "")
        LOGGER.debug(
            f"[{filename}] 单轮翻译 | backend={self.eng_type} | "
            f"mode={self.restore_context_mode} | "
            f"history={len(history_text.splitlines()) if history_text else 0}行 | "
            f"guideline={self.pj_config.getKey('gpt.translation_guideline') or '-'} | "
            f"global={'✓' if self._global_prompt else '✗'} | "
            f"filemeta={'✓' if self._resolve_file_metadata(filename) is not None else '✗'} | "
            f"batchmeta={'✓' if self._resolve_batch_metadata(filename) is not None else '✗'} | "
            f"gptdict={'✗' if not gptdict else f'{gptdict.count(chr(124))}条'}"
        )
        return prompt_req

    def _format_restore_context_line(self, current_tran: CSentense) -> str:
        """单轮上下文恢复的单行格式：sig 固定为 "old" 的 jsonline（id/name/dst）。

        dst 用 encode_line_breaks_for_prompt 编码为 <br>，与本轮输入的 dst 同一入口
        （缓存译文恒为真实 \\n，故只需把真实换行/占位符变体收为 <br>）：历史里若保留
        真实换行，会与「译文换行一律用 <br> 表示」的规则自相矛盾，模型可能据此在
        正文里省掉 <br> 或改吐别的写法。取值与本轮输入一致，优先已校对译文
        （proofread_zh），否则回退初译（pre_dst）。

        边界：历史行拿不到本批 n_symbol（可跨批次/跨符号），故「契约统一前的旧缓存
        字面符号」不会在这里被折算。仅影响旧缓存下的提示词：历史里残留的字面 \\n 写法
        可能被模型模仿，而解析与输出侧都不折算字面文本，故新译文有可能带上字面写法。
        """
        speaker_name = current_tran.get_speaker_name()
        speaker = speaker_name if speaker_name else "null"
        tmp_obj = {
            "id": current_tran.index,
            "name": speaker,
            "dst": encode_line_breaks_for_prompt(
                current_tran.proofread_zh or current_tran.pre_dst, ""
            ),
        }
        if speaker == "null":
            del tmp_obj["name"]
        return self._encode_sig_jsonline("old", tmp_obj)

    def _format_restore_context_payload(self, lines: List[str]) -> str:
        """历史上下文整体包装为 jsonline 代码块，与 <history_result> 段语义呼应。"""
        return "```jsonline\n" + "\n".join(lines) + "\n```"

    # 3. 调 API

    async def _call_llm(
        self,
        call_messages: list,
        filename: str,
        idx_tip: str,
        stream_line_callback: Optional[Any],
    ) -> tuple:
        """
        传递提示词和输入内容至 API（流程第 3 步）。

        将包含完整历史的 messages 一次性发送给 API（多轮对话模式），
        流式模式下通过 stream_line_callback 边收边解析。

        Args:
            call_messages: 完整 messages（历史 + 本轮 user，可选 assistant 预填充）
            filename: 文件名
            idx_tip: 索引提示（用于日志/错误定位）
            stream_line_callback: 流式解析回调（由 translate 绑定本次调用上下文）

        Returns:
            (raw_resp, token)
        """
        return await self.ask_chatbot(
            messages=call_messages,
            file_name=f"{filename}:{idx_tip}",
            stream_line_callback=stream_line_callback,
        )

    # 4. 返回结果解析和处理

    def _parse_stream_lines(
        self,
        lines: list,
        is_final_chunk: bool,
        *,
        trans_list: CTransList,
        n_symbol: str,
        sig_list: List[str],
        key_name: str,
        emit_runtime_success: bool,
        filename: str,
        parsed_result_trans_list: list,
        cursor: dict,
    ) -> bool:
        """
        流式结果解析（流程第 4 步，独立方法）。

        由 ask_chatbot 在流式输出时逐批调用，对收到的若干行做 sig 定位与
        逐行校验，成功则写入 parsed_result_trans_list。解析失败时记录错误信息
        到 cursor["error"] 并返回 False，触发流式中断。

        Args:
            lines: 本批次收到的文本行列表
            is_final_chunk: 是否为最后一批（本实现无需特殊处理）
            trans_list / n_symbol / sig_list / key_name: 与 translate 调用一致的上下文
            emit_runtime_success: 是否向服务端上报成功（翻译模式为 True）
            filename: 文件名（用于运行态成功上报）
            parsed_result_trans_list: 累积的解析结果列表（原地追加）
            cursor: 流式游标 {"i","success_count","started","error"}

        Returns:
            是否继续流式（False 表示请求中断）
        """
        del is_final_chunk  # 当前实现无需区分末批
        if cursor.get("error"):
            return False
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            # 跳过 markdown 代码块标记
            if line.startswith("```"):
                continue
            # 定位第一个有效 jsonline 行的起始位置
            if not cursor["started"]:
                sig_start = re.search(r"\b[a-z0-9]{3}\|\{\"id\"", line)
                if sig_start:
                    line = line[sig_start.start() :]
                    cursor["started"] = True
                else:
                    continue
            line = fix_quotes(line)
            parse_ok, parse_error = self._parse_jsonline_result_line(
                line,
                trans_list,
                self.get_last_chatbot_model(),
                n_symbol,
                key_name,
                cursor,
                parsed_result_trans_list,
                filename=filename,
                emit_runtime_success=emit_runtime_success,
                sig_list=sig_list,
            )
            if not parse_ok:
                cursor["error"] = parse_error
                return False
        return True

    def _parse_non_stream_text(
        self,
        result_text: str,
        trans_list: CTransList,
        token,
        n_symbol: str,
        key_name: str,
        sig_list: List[str],
        filename: str,
    ) -> tuple:
        """
        非流式结果解析（流程第 4 步，独立方法）。

        对完整响应文本逐行调用逐行校验，遇到首处失败即中断并返回错误信息。

        Args:
            result_text: 已做 </think> 截断、代码块提取、sig 定位后的响应文本
            trans_list: 本批评句
            token: API 返回 token（取其 model_name）
            n_symbol: 换行符标记
            key_name: 目标字段名（dst / newdst）
            sig_list: 签名列表（防串行校验）
            filename: 文件名（用于运行态成功上报）

        Returns:
            (result_trans_list, success_count, error_message, last_i)
            - result_trans_list: 成功解析结果列表
            - success_count: 成功句数
            - error_message: 非空表示解析失败原因
            - last_i: 最后一个成功句在 trans_list 中的下标
        """
        i = -1
        success_count = 0
        result_trans_list = []
        error_message = ""
        for line in result_text.splitlines():
            parse_ok, parse_error = self._parse_jsonline_result_line(
                line,
                trans_list,
                getattr(token, "model_name", ""),
                n_symbol,
                key_name,
                {"i": i, "success_count": success_count},
                result_trans_list,
                filename=filename,
                emit_runtime_success=False,
                sig_list=sig_list,
            )
            if not parse_ok:
                error_message = parse_error
                break
            i += 1
            success_count += 1
            if i >= len(trans_list) - 1:
                break
        return result_trans_list, success_count, error_message, i

    def _parse_jsonline_result_line(
        self,
        line: str,
        trans_list: CTransList,
        model_name: str,
        n_symbol: str,
        key_name: str,
        cursor: dict,
        result_trans_list: list,
        filename: str = "",
        emit_runtime_success: bool = False,
        emitted_success_indices: Optional[Set[int]] = None,
        sig_list: Optional[List[str]] = None,
    ) -> tuple[bool, str]:
        # 先校验返回值非空/有效，再解析
        if not line or not isinstance(line, str):
            return False, f"待解析行为空或类型异常：{type(line).__name__}"
        if "|" not in line:
            return False, f"jsonline缺少sig前缀：{line}"
        line_sig, line = line.split("|", 1)
        try:
            line_json = json.loads(line)
        except Exception:
            return False, f"json无法解析行：{line}"

        cursor["i"] += 1
        i = cursor["i"]
        if (
            not isinstance(line_json, dict)
            or "id" not in line_json
            or type(line_json["id"]) != int
            or i > len(trans_list) - 1
        ):
            return False, f"{line}句无法解析"

        line_id = line_json["id"]
        if sig_list is not None:
            if line_sig != sig_list[i]:
                return False, f"第{trans_list[i].index}句疑似串行：期望{sig_list[i]}，实际{line_sig}"
        if line_id != trans_list[i].index:
            return False, f"{line_id}句id未对应{trans_list[i].index}"

        if key_name not in line_json or type(line_json[key_name]) != str:
            return False, f"第{trans_list[i].index}句找不到{key_name}"

        line_dst = line_json[key_name]
        if trans_list[i].post_src != "" and line_dst == "":
            return False, f"第{trans_list[i].index}句空白"
        if "�" in line_dst:
            return False, f"第{trans_list[i].index}句包含乱码：{line_dst}"

        line_dst = self._normalize_parsed_translation_text(
            line_dst, trans_list[i], n_symbol
        )

        return self._append_parsed_translation_result(
            trans_list[i],
            line_dst,
            model_name,
            cursor,
            result_trans_list,
            filename=filename,
            emit_runtime_success=emit_runtime_success,
            emitted_success_indices=emitted_success_indices,
            result_index=i,
        )

    def _handle_parse_result(
        self,
        *,
        raw_resp: str,
        token: COpenAIToken,
        trans_list: CTransList,
        n_symbol: str,
        sig_list: List[str],
        is_stream: bool,
        stream_error_msg: str,
        stream_cursor: dict,
        stream_parsed_list: list,
        idx_tip: str,
        filename: str,
        proofread: bool,
        call_messages: list,
        prefill_used: bool,
        persist_conversation: bool = True,
    ) -> tuple:
        """
        解析结果处理（流程第 4 步收尾）。

        根据流式/非流式路径统一判定是否解析成功，失败时记录运行时错误并做
        失败兜底（标 (Failed)）；成功且 persist_conversation 时将本轮 assistant
        回复追加进多轮对话历史。

        Args:
            raw_resp: API 原始返回文本
            token: API 返回 token
            trans_list / n_symbol / sig_list: 与 translate 一致的上下文
            is_stream: 是否为流式响应
            stream_error_msg: 流式解析错误信息（非流式为空）
            stream_cursor: 流式游标（含已处理行位置 i）
            stream_parsed_list: 流式已解析结果列表
            idx_tip / filename / proofread: 上下文
            call_messages: 本轮完整 messages
            prefill_used: 是否使用了 jailbreak 预填充
            persist_conversation: 是否回写多轮对话历史（单轮模式为 False）

        Returns:
            (success_count, result_trans_list)
        """
        # 统一做 </think> 截断、代码块提取、sig 定位与引号修正。
        # 与稀疏修复轮共用 utils.preprocess_jsonline_response 入口；
        # merge_code_blocks=False 保持翻译轮「取首个代码块」现状
        # （修复轮经 BaseFixRound 走默认合并，两轮行为各自保持）。
        result_text = preprocess_jsonline_response(
            raw_resp or "", merge_code_blocks=False
        )

        key_name = "dst" if not proofread else "newdst"

        i = -1
        success_count = 0
        result_trans_list = []
        error_flag = False
        error_message = ""

        if result_text == "":
            error_message = "输出为空/被拦截"
            error_flag = True

        if is_stream:
            # 流式模式：结果由 _parse_stream_lines 边收边解析填入
            if stream_error_msg:
                error_message = stream_error_msg
                error_flag = True
            result_trans_list = stream_parsed_list
            success_count = len(stream_parsed_list)
            i = stream_cursor["i"]
        else:
            # 非流式模式：对完整响应逐行解析
            (
                result_trans_list,
                success_count,
                error_message,
                i,
            ) = self._parse_non_stream_text(
                result_text, trans_list, token, n_symbol, key_name, sig_list, filename
            )
            if error_message:
                error_flag = True

        # 快照真实翻译成功句数，用于区分「整批失败」与「部分成功」
        real_success_count = success_count

        # 部分成功时清除错误标记（仅流式，非流式由失败兜底统一处理）
        if is_stream:
            if success_count > 0 and not stream_error_msg:
                error_flag = False

        # 无任何有效结果时标记为错误
        if not error_flag and success_count <= 0 and not result_trans_list:
            error_message = "未解析到有效句子"
            error_flag = True

        if error_flag:
            # 记录运行时错误到服务端，供桌面端展示
            self._record_runtime_error(
                kind="parse",
                message=error_message,
                filename=filename,
                index_range=str(idx_tip),
                model=getattr(token, "model_name", "") or None,
                level="warning",
            )

            LOGGER.warning(
                f"[解析错误][{filename}:{idx_tip}]解析结果出错：{error_message}"
            )
            # 不进行重试，直接将本轮标记为翻译失败并返回兜底结果
            LOGGER.error(
                f"[解析错误][{filename}:{idx_tip}]解析出错，跳过本轮翻译"
            )
            # 失败兜底起点：流式用 cursor 位置，非流式从最后一个成功句之后开始
            fallback_start = (
                i if is_stream else (0 if i < 0 else i + 1)
            )
            i = self._append_parse_failure_fallback_results(
                trans_list,
                fallback_start,
                result_trans_list,
                getattr(token, "model_name", ""),
                proofread=proofread,
                retain_failed=False,  # 失败句子不保留：pre_dst 保持空，由上层重新入队重试
                translate_failed_prefix="(Failed)",
                translate_problem_message="翻译失败",
                proofread_problem_message="翻译失败",
                proofread_problem_append=True,
            )
            return i, result_trans_list, real_success_count
        elif error_message:
            LOGGER.warning(
                f"[{filename}:{idx_tip}]解析了{len(trans_list)}句中的{success_count}句，"
                f"存在问题：{error_message}"
            )

        # 回写对话历史：将本轮 assistant 回复追加进多轮对话，供后续轮次复用上下文
        # （单轮模式无对话可回写，跳过）
        if persist_conversation:
            assistant_reply = raw_resp or ""
            if prefill_used:
                # 用真实回复替换第一轮中的 assistant 预填充，避免出现连续的 assistant 消息
                new_conv = call_messages[:-1] + [
                    {"role": "assistant", "content": assistant_reply}
                ]
            else:
                new_conv = call_messages + [
                    {"role": "assistant", "content": assistant_reply}
                ]
            self.conversations[filename] = self._trim_conversation(new_conv)

        # 翻译完成
        return success_count, result_trans_list, success_count

    # 生命周期 / 状态管理

    def __init__(
        self,
        config: CProjectConfig,
        eng_type: str,
        proxy_pool: Optional[CProxyPool],
        token_pool: COpenAITokenPool,
    ) -> None:
        """
        初始化 ForGalJsonTranslate 翻译器实例

        加载 jsonline 格式专用的 Prompt 模板与对话模式（gpt.chatMode）相关配置，
        初始化 OpenAI 兼容客户端；多轮模式下为每个文件维护独立的对话历史。

        Args:
            config: 项目配置对象，包含 gpt.enhance_jailbreak 等翻译参数
            eng_type: 翻译引擎类型标识（如 "gpt-4o"）
            proxy_pool: 代理池对象，为 None 时不使用代理
            token_pool: API Token 池，管理多个 API 密钥的轮换
        """
        super().__init__(config, eng_type, proxy_pool, token_pool)
        # 对话模式：multi=多轮对话（默认，历史由对话携带）；single=单轮（每批请求独立，
        # 全量提示词 + [history_result] 按 restoreContextMode 注入历史，token 消耗更高）
        mode = config.getKey("gpt.chatMode")
        self.chat_mode = mode if mode in ("multi", "single") else "multi"
        if mode not in (None, "multi", "single"):
            LOGGER.warning(f"[翻译后端] gpt.chatMode 配置值无效：{mode!r}，已回退 multi")
        # 提示词按模式选择：单轮用专用任务段（历史经 [history_result] 注入的语义）；
        # 用户模板 override 在其后应用，对两种模式同等生效
        self.trans_prompt = (
            FORGAL_JSON_TRANS_PROMPT if self.chat_mode == "multi" else FORGAL_JSON_TRANS_PROMPT_SINGLE
        )
        self.system_prompt = FORTRANS_SYSTEM
        self._apply_internal_prompt_template_overrides()
        # 单轮模式的上下文恢复载体（restore_context 写、_apply_history_result 读）
        self.last_translations: dict[str, str] = {}
        # [history_result] 占位符缺失告警只发一次，避免每批刷屏
        self._history_placeholder_warned = False
        # 读取增强 jailbreak 配置：当模型拒绝翻译时，通过在 assistant 角色
        # 预输出 ```jsonline 来引导模型输出正确格式（多轮仅第一轮；单轮每请求独立可用）
        if val := config.getKey("gpt.enhance_jailbreak"):
            self.enhance_jailbreak = val
        else:
            self.enhance_jailbreak = False

        # 多轮对话状态（conversations/裁剪/强制首轮标记）由 MultiRoundChatMixin 统一管理
        self._init_multi_round_chat(config)

        # 文件名 -> 剧情元数据：由上层在翻译前通过 set_file_metadata 注入（显式覆盖，
        # 优先级高于从 pass1_cache 惰性载入的文件级元数据）。
        self.file_metadata_map: dict[str, FileMetaData] = {}

        # 从 pass1_cache/*.meta.json 惰性载入的文件名->剧情元数据映射（供缺显式注入时使用）
        self._file_metadata_by_file: dict[str, FileMetaData] = {}
        self._file_metadata_loaded: bool = False
        # 保存项目配置以便惰性定位 pass1_cache 中的文件级元数据
        self.project_config = config

        # 文件名 -> 批次级元数据：由上层显式注入（优先级高于自动载入）。
        self.batch_metadata_map: dict[str, BatchMetadata] = {}
        # 从 pass2_cache/*.batch.json 惰性载入的「文件名 -> 批次级元数据」映射（惰性一次）。
        self._batch_metadata_by_file: dict[str, BatchMetadata] = {}
        self._batch_metadata_loaded: bool = False

        # H 场景用词不当词库（hCheckDict）惰性加载缓存：None=未加载，[]=加载结果为空
        self._h_check_words: Optional[list] = None
        # H 档位阈值缓存（internals.hLevels，惰性解析一次；见 _h_thresholds）
        self._h_thresholds_cache: Optional[Tuple[float, float, float]] = None
        # H 禁用词注入开关/上限缓存（internals.hForbiddenWords；见 _h_forbidden_cfg）
        self._h_forbidden_cfg_cache: Optional[dict] = None

        self.last_file_name = ""
        self.init_chatbot(eng_type=eng_type, config=config)
        LOGGER.info(
            f"[翻译后端] 对话模式：{'多轮对话' if self.chat_mode == 'multi' else '单轮独立请求'}"
        )

        # 惰性载入的全局提示词（GlobalPrompt）
        self._global_prompt: Optional[dict] = None
        self._global_prompt_loaded: bool = False
        # 惰性载入的剧情路线图（PlotRouteMap）
        self._plot_route_map: Optional[dict] = None
        self._plot_route_map_loaded: bool = False

    # ── GlobalPrompt 上下文注入（实现见 GalTransl.Backend.context） ──

    def _ensure_global_prompt_loaded(self) -> None:
        from GalTransl.Backend.context import ensure_global_prompt_loaded
        ensure_global_prompt_loaded(self, "ForGalJsonTranslate")

    def _format_global_prompt_block(self, filename: str = "") -> str:
        from GalTransl.Backend.context import format_global_prompt_with_route_lazy
        return format_global_prompt_with_route_lazy(self, "ForGalJsonTranslate", filename)

    def _ensure_plot_route_map_loaded(self) -> None:
        from GalTransl.Backend.context import ensure_plot_route_map_loaded
        ensure_plot_route_map_loaded(self, "ForGalJsonTranslate")

    def _format_route_context_for_file(self, filename: str) -> str:
        from GalTransl.Backend.context import format_route_context_for_file_lazy
        return format_route_context_for_file_lazy(self, "ForGalJsonTranslate", filename)

    def set_file_metadata(self, file_metadata: FileMetaData, filename: str = "") -> None:
        """
        设置指定文件的文件级元数据。

        应在调用 batch_translate / translate 之前、针对每个文件调用一次。
        元数据仅会在该文件的「第一轮对话」中写入，后续轮次不再重复发送。

        Args:
            file_metadata: 文件级元数据对象
            filename: 关联的文件名；为空字符串时作为默认元数据
        """
        self.file_metadata_map[filename] = file_metadata

    def _ensure_file_metadata_loaded(self) -> None:
        """惰性载入 pass1_cache 文件级元数据（仅执行一次）。"""
        if self._file_metadata_loaded:
            return
        self._file_metadata_loaded = True
        if getattr(self, "project_config", None) is None:
            return
        try:
            self._file_metadata_by_file = load_file_metadata_map(self.project_config)
            LOGGER.info(
                f"[ForGalJsonTranslate] 已载入文件级元数据（pass1_cache），"
                f"共 {len(self._file_metadata_by_file)} 个文件有文件级元数据"
            )
        except Exception as e:
            LOGGER.warning(f"[ForGalJsonTranslate] 载入文件级元数据失败，已跳过剧情元数据：{e}")
            self._file_metadata_by_file = {}

    def _resolve_file_metadata(self, filename: str) -> Optional[FileMetaData]:
        """解析指定文件应使用的剧情元数据。

        优先级：
            1. 显式注入：上层通过 set_file_metadata 为该文件（或空串默认）设置的元数据；
            2. 自动载入：pass1_cache 中 ``id`` 与该文件匹配的 {filename}.meta.json。

        文件名可能带分批后缀（如 ``file_0``），自动载入阶段会尝试剥离末尾 ``_<数字>``
        再与 ``id`` 匹配（例如 ``02_kar_god01.txt.json_0`` -> ``02_kar_god01.txt.json``）；
        旧版本 pass1 产物按 basename 存 id，子目录扁平化名查询时按 basename 回退命中。
        两者皆无则返回 None。
        """
        explicit = self.file_metadata_map.get(filename)
        if explicit is not None:
            return explicit
        # 显式注入的 key 可能带分批后缀（如 name_0）；翻译轮以带后缀名精确命中，
        # 改进轮等以原始名查询时按剥离后缀兜底匹配，避免分片文件丢失剧情元数据。
        stripped = strip_chunk_suffix(filename)
        for k, v in self.file_metadata_map.items():
            if strip_chunk_suffix(k) == stripped:
                return v
        self._ensure_file_metadata_loaded()
        for name in metadata_key_candidates(filename):
            md = self._file_metadata_by_file.get(name)
            if md is not None:
                if name != filename:
                    LOGGER.debug(
                        f"[ForGalJsonTranslate] {filename} 文件级元数据按「{name}」命中"
                        f"（文件名口径回退）"
                    )
                return md
        return None

    def _ensure_batch_metadata_loaded(self) -> None:
        """惰性载入 pass2_cache 批次级元数据（仅执行一次）。"""
        if self._batch_metadata_loaded:
            return
        self._batch_metadata_loaded = True
        if getattr(self, "project_config", None) is None:
            return
        try:
            self._batch_metadata_by_file = load_batch_metadata_map(self.project_config)
            LOGGER.info(
                f"[ForGalJsonTranslate] 已载入批次级元数据（pass2_cache），"
                f"共 {len(self._batch_metadata_by_file)} 个文件有批次元数据"
            )
        except Exception as e:
            LOGGER.warning(f"[ForGalJsonTranslate] 载入批次级元数据失败，已跳过批次元数据：{e}")
            self._batch_metadata_by_file = {}

    def _resolve_batch_metadata(self, filename: str) -> Optional[BatchMetadata]:
        """解析指定文件应使用的批次级元数据（显式注入 > 自动载入）。

        键候选顺序（metadata_key_candidates）：原样（新扁平化键）→ 剥 ``_N``
        分批后缀 → 还原 ``-}`` 分隔符后的 basename（旧版本 pass2 产物键回退）。
        """
        explicit = self.batch_metadata_map.get(filename)
        if explicit is not None:
            return explicit
        self._ensure_batch_metadata_loaded()
        for name in metadata_key_candidates(filename):
            bm = self._batch_metadata_by_file.get(name)
            if bm is not None:
                if name != filename:
                    LOGGER.debug(
                        f"[ForGalJsonTranslate] {filename} 批次级元数据按「{name}」命中"
                        f"（文件名口径回退）"
                    )
                return bm
        return None

    def _group_by_batch_metadata(
        self, translist_unhit: CTransList, filename: str
    ) -> List[CTransList]:
        """按批次级元数据语义段边界对句子分组。

        每组句子 ``runtime_index`` 同属一个语义段（边界对齐、不跨段），段外句入尾组。
        无/空元数据或零有效段时返回 ``[translist_unhit]``（调用方退化为原固定切片，待废弃）。
        有元数据时每段作单一翻译单元发送，大段不二次切割（Option A：共用文件对话）。
        """
        bm = self._resolve_batch_metadata(filename)
        if bm is None or not getattr(bm, "batches", None):
            # 待废弃：无/空 BatchMetadata 时退化为整文件一次翻译（count 切批入口），将由 BatchMetadata 取代
            return [list(translist_unhit)]

        segs = []
        for b in bm.batches:
            if not isinstance(b, dict):
                continue
            rng = parse_interval(b.get("区间") or b.get("interval"))
            if rng is None:
                continue
            segs.append((rng[0], rng[1], b))
        segs.sort(key=lambda x: (x[0], x[1]))
        if not segs:
            # 待废弃：无/空 BatchMetadata 时退化为整文件一次翻译（count 切批入口），将由 BatchMetadata 取代
            return [list(translist_unhit)]

        def _gi(t):
            gi = getattr(t, "runtime_index", None)
            if not isinstance(gi, int):
                gi = getattr(t, "index", None)
            return gi if isinstance(gi, int) else None

        seg_lists = [[] for _ in segs]
        ungrouped = []
        for t in translist_unhit:
            gi = _gi(t)
            if gi is None:
                ungrouped.append(t)
                continue
            placed = False
            for i, (s_lo, s_hi, _b) in enumerate(segs):
                if s_lo <= gi <= s_hi:
                    seg_lists[i].append(t)
                    placed = True
                    break
            if not placed:
                ungrouped.append(t)
        groups = [lst for lst in seg_lists if lst]
        if ungrouped:
            groups.append(ungrouped)
        # 待废弃：全部未分组时退化为整文件一次翻译（count 切批入口），将由 BatchMetadata 取代
        return groups if groups else [list(translist_unhit)]

    @staticmethod
    def _trans_global_range(trans_list: CTransList) -> tuple:
        """取本批句子的**全局行号**闭区间 [lo, hi]。

        优先使用与 BatchMetadata 区间同源的 runtime_index（文件内全局行号），
        缺失时回退到 index。空列表返回 (0, -1)（不与任何区间相交）。
        """
        lo = None
        hi = None
        for trans in trans_list:
            gi = getattr(trans, "runtime_index", None)
            if not isinstance(gi, int):
                gi = getattr(trans, "index", None)
            if not isinstance(gi, int):
                continue
            lo = gi if lo is None else min(lo, gi)
            hi = gi if hi is None else max(hi, gi)
        if lo is None:
            return 0, -1
        return lo, hi

    def _format_batch_metadata_block(
        self, batch_metadata: BatchMetadata, lo: int, hi: int
    ) -> str:
        """把与本批行号区间 [lo, hi] 相交的批次级元数据格式化为提示词附加段落。

        按 h 强度分 4 档渲染，各档分别给出差异化翻译指导（默认阈值下）：
        [0,0.25) 标准非h / [0.25,0.5) 少量h氛围 / [0.5,0.75) h浓厚无性行为 /
        [0.75,1] h浓厚有性行为。档位阈值可经 internals.hLevels 配置（整数百分比），
        H 档位（intimate/explicit）额外注入项目 hCheckDict 禁用词表
        （词数上限可经 internals.hForbiddenWords 配置）。仅注入相关区间，避免整份
        区间表膨胀提示词。无相交区间时返回空串。
        """
        segments = batch_metadata.segments_in_range(lo, hi)
        if not segments:
            return ""

        thresholds = self._h_thresholds()
        # 按档位聚合区间行，档位顺序即渲染顺序
        grouped: dict[str, list[str]] = {"normal": [], "tension": [], "intimate": [], "explicit": []}
        for b in segments:
            rng = parse_interval(b.get("区间") or b.get("interval"))
            if rng is None:
                continue
            b_lo, b_hi = rng
            view = str(b.get("视角", "") or "").strip() or "未标注"
            atmos = str(b.get("氛围", "") or "").strip() or "未标注"
            tone = str(b.get("用词色彩", "") or "").strip() or "未标注"
            h_val = coerce_h_value(b.get("h", b.get("H", False)))
            line = (
                f"- 区间[{b_lo}-{b_hi}] 视角:{view} 氛围:{atmos} "
                f"H:{h_val:.1f} 用词色彩:{tone}"
            )
            grouped[_h_level(h_val, thresholds)].append(line)

        _GUIDE_BY_LEVEL = {
            "normal": NORMAL_BATCH_GUIDE,
            "tension": H_TENSION_GUIDE,
            "intimate": H_INTIMATE_GUIDE,
            "explicit": H_BATCH_GUIDE,
        }
        forbidden_cfg = self._h_forbidden_cfg()
        blocks: list[str] = []
        for level in ("normal", "tension", "intimate", "explicit"):
            lines = grouped.get(level) or []
            if not lines:
                continue
            guide = _GUIDE_BY_LEVEL[level]
            block = "\n".join([guide, *lines])
            # 禁用词只对 H 档位（intimate/explicit）注入，可经配置整体关闭
            if level in ("intimate", "explicit") and forbidden_cfg["enabled"]:
                forbidden = self._format_h_forbidden_words(forbidden_cfg["limit"])
                if forbidden:
                    block += f"\n{forbidden}"
            blocks.append(block)
        if not blocks:
            return ""

        return (
            "\n<batch_metadata>\n"
            "本文件已按剧情划分为若干翻译区间，本批涉及的区间及其翻译指导如下"
            "（行号为文件内全局行号）：\n"
            f"{chr(10).join(blocks)}\n"
            "</batch_metadata>\n"
            "请依据每句所处区间，采用对应的视角、氛围与用词色彩进行翻译；"
            "每批次仅提供本批涉及的区间指导，请结合上下文保持区间内风格统一、区间之间自然过渡。\n"
        )

    def _group_is_h_scene(self, group: CTransList, filename: str) -> bool:
        """判断本批待译句子组是否处于 h 场景（供字典按场景分流注入）。

        与 _format_batch_metadata_block 的 H 判定同用 is_h_value，阈值取
        internals.hLevels.intimate（默认 0.5），故两侧口径始终一致。
        注意：字典分流是二元的 h/非h，低于 intimate 阈值的 tension 档不属于字典
        分流的 H 场景，仅 _format_batch_metadata_block 会为其渲染 H_TENSION_GUIDE。
        无元数据/空组时回退非 h。
        """
        bm = self._resolve_batch_metadata(filename)
        if bm is None or not getattr(bm, "batches", None):
            return False
        lo, hi = self._trans_global_range(group)
        if hi < lo:
            return False
        intimate = self._h_thresholds()[1]
        return any(
            is_h_value(b.get("h", b.get("H", False)), intimate)
            for b in bm.segments_in_range(lo, hi)
        )

    def _format_h_forbidden_words(self, limit: Optional[int] = None) -> str:
        """把项目 hCheckDict 词库格式化为 H 区间禁用词提示段。

        词数不超过 limit 时全量列出，超出时截断为省略提示，避免提示词过长。
        limit 默认取 _H_FORBIDDEN_DEFAULT_LIMIT（20）；非法值一律回退默认。
        词条经 _h_word_text 归一化，兼容 load_h_check_words 返回的 DictWordMatcher 列表。
        """
        words = self._resolve_h_check_words()
        if not words:
            return ""
        cap = (
            limit
            if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
            else _H_FORBIDDEN_DEFAULT_LIMIT
        )
        if len(words) <= cap:
            listed = "、".join(_h_word_text(w) for w in words)
        else:
            listed = "、".join(_h_word_text(w) for w in words[:cap]) + "…………等词语"
        return H_BATCH_FORBIDDEN.format(words=listed)

    def _h_config(self) -> object:
        """H 相关配置的宿主对象（project_config 优先，回退基类 pj_config）。"""
        return getattr(self, "project_config", None) or getattr(self, "pj_config", None)

    def _h_thresholds(self) -> Tuple[float, float, float]:
        """H 档位三点阈值（tension/intimate/explicit，0-1），惰性解析并缓存一次。"""
        cached = getattr(self, "_h_thresholds_cache", None)
        if cached is None:
            cached = resolve_h_thresholds(self._h_config())
            self._h_thresholds_cache = cached
        return cached

    def _h_forbidden_cfg(self) -> dict:
        """H 禁用词注入开关与词数上限（internals.hForbiddenWords），惰性缓存一次。"""
        cached = getattr(self, "_h_forbidden_cfg_cache", None)
        if cached is not None:
            return cached
        cfg = {"enabled": True, "limit": _H_FORBIDDEN_DEFAULT_LIMIT}
        get_key = getattr(self._h_config(), "getKey", None)
        if get_key is not None:
            cfg["enabled"] = coerce_bool(
                get_key("internals.hForbiddenWords.enabled", True), default=True
            )
            raw_limit = get_key(
                "internals.hForbiddenWords.limit", _H_FORBIDDEN_DEFAULT_LIMIT
            )
            limit = _H_FORBIDDEN_DEFAULT_LIMIT
            # bool 是 int 的子类，显式排除，避免 true 被当成上限 1 而误截断词表
            if not isinstance(raw_limit, bool):
                try:
                    limit = int(float(raw_limit))
                except (TypeError, ValueError):
                    LOGGER.warning(
                        f"[ForGalJsonTranslate] internals.hForbiddenWords.limit 不是数字"
                        f"（{raw_limit!r}），回退 {_H_FORBIDDEN_DEFAULT_LIMIT}"
                    )
                    limit = _H_FORBIDDEN_DEFAULT_LIMIT
            cfg["limit"] = limit if limit >= 1 else _H_FORBIDDEN_DEFAULT_LIMIT
        self._h_forbidden_cfg_cache = cfg
        return cfg

    def _resolve_h_check_words(self) -> list:
        """从项目配置 hCheckDict 惰性加载 H 场景用词不当词库（仅一次）。

        复用 Problem.load_h_check_words 的解析规则；加载失败返回空列表。
        """
        if self._h_check_words is not None:
            return self._h_check_words
        self._h_check_words = []
        try:
            from GalTransl.ConfigHelper import initDictList
            from GalTransl.Problem import load_h_check_words

            cfg = getattr(self, "project_config", None)
            if cfg is None:
                return self._h_check_words
            dict_cfg = cfg.getDictCfgSection() or {}
            # h 禁用词：forbiddenDictH 优先，未配置时回退旧 hCheckDict
            h_dict_list = dict_cfg.get("forbiddenDictH", dict_cfg.get("hCheckDict", []))
            default_dir = dict_cfg.get("defaultDictFolder", "")
            project_dir = cfg.getProjectDir()
            self._h_check_words = load_h_check_words(
                initDictList(h_dict_list, default_dir, project_dir)
            )
            if self._h_check_words:
                LOGGER.info(
                    f"[ForGalJsonTranslate] 已载入 H 场景用词不当词库，"
                    f"{len(self._h_check_words)} 词"
                )
        except Exception as e:
            LOGGER.warning(
                f"[ForGalJsonTranslate] 加载 H 场景用词不当词库失败，跳过：{e}"
            )
            self._h_check_words = []
        return self._h_check_words

    # 对外入口

    async def translate(
        self,
        trans_list: CTransList,
        gptdict: str = "",
        proofread: bool = False,
        filename: str = "",
        file_metadata: Optional[FileMetaData] = None,
    ) -> tuple[int, CTransList]:
        # 流程 1：输入处理、编码 jsonline
        idx_tip = self._build_idx_tip(trans_list)

        # 若本次调用显式传入了元数据，记录到按文件隔离的元数据表中
        if file_metadata is not None:
            self.file_metadata_map[filename] = file_metadata

        input_list, sig_list, n_symbol, input_src = self._build_input_jsonlines(
            trans_list, proofread, filename
        )

        # 按全局行号区间解析 BatchMetadata，格式化为首轮附加段（仅首轮注入）
        batch_metadata_block = ""
        _bm = self._resolve_batch_metadata(filename)
        if _bm is not None:
            _lo, _hi = self._trans_global_range(trans_list)
            batch_metadata_block = self._format_batch_metadata_block(_bm, _lo, _hi)

        # 简单重试机制：最多 3 轮，失败后重置会话为仅 [system] 并以首轮方式重建
        MAX_RETRIES = 3
        attempt = 0
        # 本批是否强制首轮构建（仅读一次，避免在重试循环中重复消费标记）
        force_first_round = filename in self._force_first_round_files

        while True:
            # 流程 2：提示词拼接（按对话模式分派）
            if self.chat_mode == "single":
                # 单轮模式：每批请求独立，全量提示词 + 滚动上下文注入
                user_content = self._build_single_round_user_content(
                    trans_list,
                    input_src,
                    gptdict,
                    filename,
                    batch_metadata_block=batch_metadata_block,
                )
            else:
                conv = self._ensure_conversation(filename)
                if force_first_round:
                    # 失败后续首批：丢弃旧历史，从 [system] 起以首轮重建
                    # （完整提示词 + 剧情元数据 + 本批 jsonline），恢复多轮连续性
                    self.conversations[filename] = [
                        {"role": "system", "content": self.system_prompt}
                    ]
                    conv = self.conversations[filename]
                    self._force_first_round_files.discard(filename)
                    force_first_round = False

                is_first_round = len(conv) <= 1

                user_content = self._build_round_user_content(
                    conv,
                    input_src,
                    gptdict,
                    filename,
                    is_first_round,
                    batch_metadata_block=batch_metadata_block,
                )

            # 实时推送当前提示词预览（前端翻译控制台左栏"当前提示词"，多 worker 时按 worker 分板块）
            _project_dir = self.pj_config.getProjectDir()
            try:
                LOGGER.debug(
                    f"[prompt-preview] translate 推送提示词: WORKER_ID_CTX={WORKER_ID_CTX.get()!r}, "
                    f"filename={filename!r}, idx_tip={idx_tip!r}"
                )
                set_live_snippets(
                    _project_dir,
                    prompt_preview=user_content,
                    filename=f"{filename}:{idx_tip}",
                )
            except Exception as e:
                LOGGER.warning(f"[prompt-preview] set_live_snippets 调用失败: {e}")

            if self.chat_mode == "single":
                # 单轮：messages 独立完整（system + user）；无多轮历史，
                # assistant 预填充不会产生连续 assistant 消息，可每个请求使用
                call_messages = [
                    {"role": "system", "content": self.system_prompt},
                    {"role": "user", "content": user_content},
                ]
                prefill_used = False
                if self.enhance_jailbreak:
                    call_messages.append({"role": "assistant", "content": "```jsonline"})
                    prefill_used = True
            else:
                # 组装本次调用的 messages（历史 + 本轮 user）
                call_messages = conv + [{"role": "user", "content": user_content}]

                # 增强 jailbreak 预填充：仅在「第一轮」使用，避免与多轮历史产生连续
                # 两条 assistant 消息（OpenAI 不允许）。第一轮成功后将以真实回复替换该预填充。
                prefill_used = False
                if self.enhance_jailbreak and is_first_round:
                    call_messages.append({"role": "assistant", "content": "```jsonline"})
                    prefill_used = True

            self._check_stop_requested()

            # 单 worker 模式下打印翻译上下文摘要，方便调试
            if self.pj_config.active_workers == 1:
                _label = '校对' if proofread else '翻译'
                _round = (
                    '单轮'
                    if self.chat_mode == "single"
                    else ('首轮' if is_first_round else '续轮')
                )
                _retry = f' 重试{attempt}' if attempt > 0 else ''
                _global = '✓' if self._global_prompt else '✗'
                _fm = '✓' if self._resolve_file_metadata(filename) is not None else '✗'
                _bm = '✓' if self._resolve_batch_metadata(filename) is not None else '✗'
                _gl = '✗' if not gptdict else f'{gptdict.count(chr(124))}条'
                _bc = self.eng_type
                _glname = self.pj_config.getKey('gpt.translation_guideline') or '-'
                LOGGER.info(
                    f"-> {_label}输入[{_round}{_retry}] | "
                    f"backend={_bc} | guideline={_glname} | "
                    f"global={_global} filemeta={_fm} batchmeta={_bm} | "
                    f"gptdict={_gl}"
                )
                LOGGER.info("->输出：")

            # 流程 3：调 API
            key_name = "dst" if not proofread else "newdst"
            stream_cursor = {"i": -1, "success_count": 0, "started": False}
            parsed_result_trans_list: List[str] = []

            # 用 lambda 把本次调用上下文绑定到流式解析方法，作为 stream_line_callback
            # 传入（每个 translate 调用各自持有一份闭包，避免并发互相干扰）
            stream_callback = lambda lines, is_final: self._parse_stream_lines(
                lines,
                is_final,
                trans_list=trans_list,
                n_symbol=n_symbol,
                sig_list=sig_list,
                key_name=key_name,
                emit_runtime_success=(not proofread),
                filename=filename,
                parsed_result_trans_list=parsed_result_trans_list,
                cursor=stream_cursor,
            )
            # 与 ForBatchMetaData 一致：LLM 调用异常本地兜底，记录运行时错误后
            # 走统一解析失败分支（标 (Failed)），不再直接上抛依赖上游 job runner。
            try:
                raw_resp, token = await self._call_llm(
                    call_messages, filename, idx_tip, stream_callback
                )
            except Exception as e:
                # 取消信号不上抛时不应被本地截获——让它沿调用栈继续上抛到
                # Service.run_job_async 的 except JobCancelledError 处正常结束任务，
                # 避免被误记成 LLM 调用失败导致"最近错误"面板出现冗余 cancel 报错。
                if isinstance(e, JobCancelledError):
                    raise
                LOGGER.error(
                    f"[LLM调用失败][{filename}:{idx_tip}] {type(e).__name__}: {e}",
                    exc_info=True,
                )
                self._record_runtime_error(
                    kind="llm",
                    message=f"{type(e).__name__}: {e}",
                    filename=filename,
                    index_range=str(idx_tip),
                    level="error",
                )
                # 空响应交给 _handle_parse_result 走失败兜底（标 (Failed)）
                raw_resp, token = "", None

            # 流程 4：解析结果
            stream_error_msg = stream_cursor.get("error", "")
            success_count, result_trans_list, real_success = self._handle_parse_result(
                raw_resp=raw_resp,
                token=token,
                trans_list=trans_list,
                n_symbol=n_symbol,
                sig_list=sig_list,
                is_stream=self.get_last_chatbot_stream(),
                stream_error_msg=stream_error_msg,
                stream_cursor=stream_cursor,
                stream_parsed_list=parsed_result_trans_list,
                idx_tip=idx_tip,
                filename=filename,
                proofread=proofread,
                call_messages=call_messages,
                prefill_used=prefill_used,
                persist_conversation=(self.chat_mode == "multi"),
            )

            # 实时推送译文预览（前端翻译控制台右栏"译文预览"）
            if result_trans_list:
                _assembled = "\n".join(str(t) for t in result_trans_list)
                try:
                    set_live_snippets(_project_dir, translation_preview=_assembled)
                except Exception:
                    pass

            # 必须用 real_success（而非 success_count）判断，因失败兜底会将 success_count 覆盖为正数
            if real_success > 0:
                # 本批（含内部重试）成功：清除可能由本批自身失败重试写入的强制首轮标记，
                # 避免下一个批次被错误地强制首轮、破坏刚恢复的多轮对话连续性。
                self._force_first_round_files.discard(filename)
                return success_count, result_trans_list

            # ===== 整批解析失败，进入重试 =====
            attempt += 1
            if attempt > MAX_RETRIES:
                LOGGER.error(
                    f"[重试耗尽][{filename}:{idx_tip}]已重试 {MAX_RETRIES} 次仍失败，放弃本批翻译"
                )
                if self.chat_mode == "multi":
                    # 标记后续批次以首轮重建：本次失败已破坏多轮连续性
                    self._force_first_round_files.add(filename)
                return success_count, result_trans_list

            if self.chat_mode == "single":
                # 单轮模式无会话状态可破坏，直接重试
                LOGGER.warning(
                    f"[重试 {attempt}/{MAX_RETRIES}][{filename}:{idx_tip}]解析失败，单轮模式直接重试"
                )
                continue

            # 重试（多轮）：重置会话为仅 [system]，以首轮方式重建
            LOGGER.warning(
                f"[重试 {attempt}/{MAX_RETRIES}][{filename}:{idx_tip}]解析失败，"
                f"重置上下文为本批首轮（仅含完整提示词+剧情元数据+本批）后重试"
            )
            self.conversations[filename] = [
                {"role": "system", "content": self.system_prompt}
            ]
            # 失败批次之后的第一个批次须以首轮重建，恢复被打断的多轮连续
            self._force_first_round_files.add(filename)

    async def batch_translate(
        self,
        filename: str,
        cache_file_path: str,
        trans_list: CTransList,
        num_pre_request: int,
        retry_failed: bool = False,
        gpt_dic: CGptDict = None,
        proofread: bool = False,
        retran_key: str = "",
        translist_hit: Optional[CTransList] = None,
        translist_unhit: Optional[CTransList] = None,
    ) -> CTransList:
        # translist_hit 为历史遗留参数（未使用）；unhit 缺省时按空列表处理
        translist_unhit = translist_unhit or []
        # 新文件：重置该文件的对话历史，确保以第一轮（含元数据）开始
        if self.last_file_name != filename:
            self.reset_conversation(filename)
            self.last_file_name = filename

        # 按批次级元数据语义段边界分组（无元数据时退化为单组）
        groups = self._group_by_batch_metadata(translist_unhit, filename)

        # 有元数据时每段作单一翻译单元（大段不二次切割）；无元数据走原固定切片
        # 待废弃：下述「无元数据」分支即 count-based 切批（num_pre_request），将被 BatchMetadata 取代
        bm = self._resolve_batch_metadata(filename)
        if bm is None or not getattr(bm, "batches", None):
            return await self._batch_translate_common(
                filename=filename,
                cache_file_path=cache_file_path,
                translist_unhit=translist_unhit,
                num_pre_request=num_pre_request,
                gpt_dic=gpt_dic,
                proofread=proofread,
                glossary_style="gpt",
                failed_markers=FAILED_MARKERS,
                h_words_list=H_WORDS_LIST,
                ensure_last_translations=True,
                h_scene=self._group_is_h_scene(translist_unhit, filename),
            )

        # 有批次元数据：每段作为单一翻译单元，组间共用同一文件对话（Option A，不重置）
        # 以保持跨段剧情/人设连续性；该段元数据在对应单元注入（_build_round_user_content 每轮均注入）。
        merged: CTransList = []
        for group in groups:
            if not group:
                continue
            res = await self._batch_translate_common(
                filename=filename,
                cache_file_path=cache_file_path,
                translist_unhit=group,
                num_pre_request=len(group),
                gpt_dic=gpt_dic,
                proofread=proofread,
                glossary_style="gpt",
                failed_markers=FAILED_MARKERS,
                h_words_list=H_WORDS_LIST,
                ensure_last_translations=True,
                force_static=True,  # 有元数据：禁用动态模式，段内不沿 numPerRequestTranslate 切
                h_scene=self._group_is_h_scene(group, filename),
            )
            merged.extend(res)
        return merged


if __name__ == "__main__":
    pass
