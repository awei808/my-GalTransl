"""翻译/元数据后端共用的纯工具函数。

与具体后端无耦合，可被 ForGalJsonTranslate、ForBatchMetaData、ForFileMetaData 等自由复用。
"""

from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Iterable, List, Optional, Tuple

from GalTransl import LOGGER
from GalTransl.Utils import nfkc_fold


# gpt.restoreContextMode 取值别名归一表：旧布尔写法与常见别名映射到三值模式
_RESTORE_CONTEXT_MODE_ALIASES = {
    "none": "none",
    "false": "none",
    "no": "none",
    "0": "none",
    "": "none",
    "lines": "lines",
    "line": "lines",
    "true": "lines",
    "yes": "lines",
    "1": "lines",
    "batches": "batches",
    "batch": "batches",
}


def normalize_restore_context_mode(raw: Any) -> str:
    """归一化 gpt.restoreContextMode 为 none/lines/batches 三值模式。

    旧布尔配置向后兼容（True→lines、False→none）；无法识别的值告警后
    回退 lines（保留上下文比静默丢弃安全）。BaseTranslate 与 MCP 项目概览
    共用本函数，保证对外透出口径一致。
    """
    if isinstance(raw, bool):
        return "lines" if raw else "none"
    mode = _RESTORE_CONTEXT_MODE_ALIASES.get(str(raw).strip().lower())
    if mode is None:
        LOGGER.warning(
            f"gpt.restoreContextMode 值 {raw!r} 无法识别，回退为 lines"
            f"（可选 none/lines/batches）"
        )
        return "lines"
    return mode


# gpt.contextBatches 允许区间（与 DefaultProjectConfig 模板注释 [1-8] 一致）
CONTEXT_BATCHES_MIN = 1
CONTEXT_BATCHES_MAX = 8


def coerce_context_batches(value: Any, default: int = 1) -> int:
    """gpt.contextBatches 归一化：非法值回退默认，超界钳制到 [1-8] 并告警。

    无上限时误写大值（如 999）会按批数×本批句数静默注入近整文件历史，
    token 成本失控且无提示，故强制钳制。
    """
    try:
        result = int(value)
    except (TypeError, ValueError):
        LOGGER.warning(f"gpt.contextBatches 值 {value!r} 非法，回退为 {default}")
        return default
    clamped = max(CONTEXT_BATCHES_MIN, min(CONTEXT_BATCHES_MAX, result))
    if clamped != result:
        LOGGER.warning(
            f"gpt.contextBatches 值 {result} 超出 "
            f"[{CONTEXT_BATCHES_MIN}-{CONTEXT_BATCHES_MAX}]，已钳制为 {clamped}"
        )
    return clamped


def detect_line_break_symbol(src_text: str) -> str:
    """
    检测原文中的换行符类型，返回用于后处理还原的换行符标记。

    将换行符判定集中到模块级函数，并在整批评句上**仅判定一次**：
    避免原来逐句判定时，因后续句子不含换行符而把已确定的 n_symbol 覆盖，
    导致解析阶段的换行符还原（<br> → 原换行符）出现错乱。

    优先级（与原逻辑一致）：
      "\\r\\n"（字面转义串，galgame 脚本中常见） > 实际 "\\r\\n" >
      "\\n"（字面转义串） > 实际 "\\n"

    Args:
        src_text: 待检测的完整原文（通常为整批评句的拼接）

    Returns:
        检测到的换行符标记；未检测到则返回 ""
    """
    if "\\r\\n" in src_text:
        return "\\r\\n"
    elif "\r\n" in src_text:
        return "\r\n"
    elif "\\n" in src_text:
        return "\\n"
    elif "\n" in src_text:
        return "\n"
    return ""


def detect_batch_line_break_symbol(post_src_list: List[str]) -> str:
    """
    对整批评句**仅判定一次**换行符类型，返回用于后处理还原的换行符标记。

    采用「逐句检测取首命中」，而**不是**把句子用 "\\n" 拼接后再检测：
    拼接分隔符 "\\n" 会混入检测串，使「字面 <br> 约定」的源（句子内容里是
    <br> 而非真实换行）被误判成 "\\n"，进而在解码阶段把 <br> 错误还原成真实
    换行，破坏源换行约定。

    逐句取首命中既保留了「整批统一单一 n_symbol」的语义，又不会引入拼接
    产生的伪换行符。

    Args:
        post_src_list: 当前批次所有句子的原文列表

    Returns:
        检测到的换行符标记；整批均无换行符则返回 ""
    """
    for src in post_src_list:
        s = detect_line_break_symbol(src)
        if s:
            return s
    return ""


# 换行占位符：<br> 及其各种写法（大小写、自闭合、尾随空格、误写的闭合标签）
# 空白只允许空格/Tab：用 \s 会连真换行一起吃掉（"a<br\n/>b" 会被折成一个 <br>）
_BR_PLACEHOLDER_RE = re.compile(r"<[ \t]*/?[ \t]*[bB][rR][ \t]*/?[ \t]*>")
_BR_PLACEHOLDER = "<br>"


def normalize_br_placeholders(text: str) -> str:
    """把 ``<br>`` 的各种写法统一为 ``<br>``（输入可能是译文，也可能是回显比较用的源文）。

    覆盖 ``<BR>``/``<br/>``/``<br />``/``<Br>``/``<br >``/``</br>`` 等模型常见
    变体：这些写法与 ``<br>`` 语义相同，若不归一会被当作普通文本留在译文里。
    仅当命中非规范写法时才输出 DEBUG 日志（批量翻译下按句记录，不打 INFO）。
    """
    hits = _BR_PLACEHOLDER_RE.findall(text)
    if not hits:
        return text
    odd = sorted({hit for hit in hits if hit != _BR_PLACEHOLDER})
    if odd:
        LOGGER.debug(f"[换行符] 占位符变体归一：{'、'.join(odd)} → {_BR_PLACEHOLDER}")
    return _BR_PLACEHOLDER_RE.sub(_BR_PLACEHOLDER, text)


def canonicalize_newlines(text: str) -> str:
    """把 ``<br>`` 变体与真实 ``\\r\\n``/``\\n`` 统一为真实 ``\\n``（**仅供比较**）。

    用于判断「模型输出是否与**当前译文**等价」（见 BaseFixRound）；原文回显判定不走
    本函数，改用 prompt_newline_key（提示词编码口径，见其说明）。不用于落盘
    （落盘走 restore_line_breaks）。

    **不折叠字面** ``\\n``/``\\r\\n`` **文本**：它可能是译文正文（如路径 ``C:\\new``），
    把「字面文本」与「真实换行」判等会漏掉真实改动。代价是字面约定项目的旧缓存
    可能多写一次 alt_dst——构建输出阶段仍按原文类型还原，不会污染落盘结果。

    与 Problem._newline_count 口径不同：那里是「换行计数」（裸 ``\\r`` 也算 1 次、
    不认 ``<br>``），这里是「等价比较」（认 ``<br>``、不折裸 ``\\r``）。用途不同，
    不要互相替换。
    """
    text = normalize_br_placeholders(text)
    text = text.replace(_BR_PLACEHOLDER, "\n")
    return text.replace("\r\n", "\n")


def encode_line_breaks_for_prompt(text: str, n_symbol: str) -> str:
    """提示词交换格式编码（src/dst 字段与回显比较键的**唯一入口**）。

    Tab → ``[t]``（解析侧会还原）；源换行符号 → ``<br>``；其余真实换行与占位符变体
    也一并收为 ``<br>``（模型直吐真实换行时口径仍一致）。``n_symbol`` 为空时**不做**
    该次替换——``str.replace("", x)`` 会在每个字符之间插入 ``x``。

    编码侧与回显判定必须共用本函数：口径一改，回显守卫就会静默失效（曾因两份实现
    分别演进导致字面约定项目的回显守卫失效）。
    """
    text = text.replace("\t", "[t]")
    # 先折真实换行、再按源符号替换：若先 replace(n_symbol="\n", "<br>")，真实 CRLF 会被
    # 拆成「裸 \r + <br>」，裸 \r 之后再也认不回来（回显比较键会漏判 CRLF 形态的回显）
    text = restore_line_breaks(text, "")
    if n_symbol:
        text = text.replace(n_symbol, _BR_PLACEHOLDER)
    return text


def prompt_newline_key(text: str, n_symbol: str) -> str:
    """提示词口径的换行比较键：编码后统一折叠为真实 ``\\n``。

    用于「模型回显原文」判定（BaseFixRound）：两侧都取**原始文本**（不经 opencc 简繁
    转换/引号重写等译文归一），保证与提示词编码完全对称——否则日文源里被 opencc
    改写的汉字（説/時間/学問…）会让两侧永不相等，多行回显漏判并写进 alt_dst。
    """
    return restore_line_breaks(encode_line_breaks_for_prompt(text, n_symbol), "\n")


def restore_line_breaks(text: str, symbol: str) -> str:
    """把译文里的换行占位符还原为指定换行符（翻译轮/修复轮/后处理共用入口）。

    1. ``<br>`` 各种变体归一为 ``<br>``；
    2. 真实 ``\\r\\n``/``\\n``（模型直吐真实换行时的兜底）收为 ``<br>``；
    3. ``symbol`` 非空时 ``<br>`` → symbol；为空时保留 ``<br>``。

    两种调用口径：
      - ``symbol="\\n"``：解析落缓存（缓存译文恒为真实 ``\\n``，与源类型无关）；
      - ``symbol=""``：把缓存里已归一化的真实换行编码回 ``<br>`` 占位符，
        供提示词使用（如 ForGalJsonTranslate 的 dst 与单轮历史上下文）。

    字面 ``\\n`` 文本不在本函数处理范围内（它可能是译文正文，误改代价高）。需要把
    「源符号/字面形态」也折算进提示词口径时，用 encode_line_breaks_for_prompt
    （提示词编码）或 prompt_newline_key（回显比较键），不要在调用点手写 replace。

    约定边界：**源本身以字面 ``<br>`` 当换行符的项目不在支持范围内**——此类源
    ``detect_line_break_symbol`` 返回 ""，本函数会把模型输出的 ``<br>`` 还原成
    真实 ``\\n``，且输出侧 get_n_symbol 认不出 ``<br>``，最终落到 gt_output 的是
    真实换行（不再是 ``<br>``）。项目约定为「单个项目最多一种换行符（四类转义）」，
    故按此处理。
    """
    text = normalize_br_placeholders(text)
    text = text.replace("\r\n", _BR_PLACEHOLDER).replace("\n", _BR_PLACEHOLDER)
    if symbol:
        text = text.replace(_BR_PLACEHOLDER, symbol)
    return text


def build_script_text(
    json_list: list,
    filename: str = "",
    tag: str = "MetaData",
    use_line_numbers: bool = False,
    flatten_whitespace: bool = False,
    accept_names_plural: bool = False,
) -> Tuple[str, int]:
    """把 json_list（每行 {name, message} 对象）拼成可读剧本正文。

    统一 ForFileMetaData / ForBatchMetaData 的剧本正文构造口径，差异由参数控制：

      - use_line_numbers：前缀 ``[行号]`` 并统计 max_index（批次划分需要）；
        行号规则与 Loader/CSplitter 的 runtime_index 一致（优先行内显式 index）。
      - flatten_whitespace：压平 \\r\\n/\\n/\\t 为空格（保护逐行结构）。
      - accept_names_plural：name 缺失时回退读取 names（兼容复数名字段）。

    同时统计字段完整性（无 message/name 的条目数）并输出日志。

    Args:
        json_list: 待拼接的条目列表（每项 dict，含 name/message 字段）。
        filename: 文件名（用于日志定位）。
        tag: 日志前缀（如 "FileMetaData" / "BatchMetaData"）。
        use_line_numbers: 是否输出 ``[行号]`` 前缀并统计 max_index。
        flatten_whitespace: 是否压平换行/制表符。
        accept_names_plural: 是否在 name 缺失时回退 names 字段。

    Returns:
        (script_text, max_index)：拼接后的正文，以及最大行号（无行号模式下为 0）。
    """
    if not isinstance(json_list, list):
        LOGGER.warning(f"[{tag}] {filename} build_script_text 收到非 list 参数")
        return "", 0

    out: List[str] = []
    max_index = 0
    no_msg = 0
    no_name = 0
    for i, item in enumerate(json_list):
        if not isinstance(item, dict):
            continue
        idx = i + 1
        if use_line_numbers:
            raw_idx = item.get("index")
            if isinstance(raw_idx, int):
                idx = raw_idx
            elif isinstance(raw_idx, str) and raw_idx.isdigit():
                idx = int(raw_idx)
            max_index = max(max_index, idx)
        name = item.get("name", "") or ""
        if not name and accept_names_plural:
            name = item.get("names", "") or ""
        msg = item.get("message", "") or ""
        if not msg:
            no_msg += 1
        if flatten_whitespace:
            msg = str(msg).replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
        if name:
            out.append(f"[{idx}] {name}：{msg}" if use_line_numbers else f"{name}：{msg}")
        else:
            if not name:
                no_name += 1
            out.append(f"[{idx}] {msg}" if use_line_numbers else str(msg))

    # 字段完整性日志
    total = len(json_list)
    if no_msg > 0:
        if no_msg == total:
            LOGGER.warning(
                f"[{tag}] {filename} 全部 {total} 个条目均无 message 字段，"
                f"提示词将为空"
            )
            return "", max_index
        LOGGER.warning(
            f"[{tag}] {filename} {no_msg}/{total} 个条目缺少 message 字段"
        )
    if no_name > 0 and no_name < total:
        LOGGER.debug(
            f"[{tag}] {filename} {no_name}/{total} 个条目无 name 字段（纯旁白行）"
        )
    return "\n".join(out), max_index


# ── 共享区间工具（批次级元数据生成与多轮翻译分组复用）──
# 历史实现中，ForBatchMetaData 与 ForGalJsonTranslate 各自重复实现区间解析，
# 对脏数据（非整数、长度不足、lo>hi 写反）的处理方式不一致且均静默丢弃。
# 下方函数统一收口，确保两模块对 LLM 产出区间的处理行为一致。


def parse_interval(raw: object) -> Optional[Tuple[int, int]]:
    """把区间字段（支持「区间」/interval，list 或 tuple）解析为 (lo, hi) 闭区间。

    统一处理两类常见情况：
      - 字段缺失 / 非 list·tuple / 长度不足 2 → 返回 None（调用方跳过该区间）
      - lo > hi（方向写反）→ 自动交换为 lo <= hi
    端点解析失败（非整数）时返回 None，调用方应跳过该区间并（可选）告警，
    而不是抛出未捕获异常。
    """
    if not isinstance(raw, (list, tuple)):
        return None
    if len(raw) < 2:
        return None
    try:
        lo = int(raw[0])
        hi = int(raw[1])
    except (TypeError, ValueError):
        return None
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


# h 值语义档位（左闭右开，默认：h >= 0.5 视为 h 区间；阈值可经 internals.hLevels 配置）：
# [0,0.25) 标准非h / [0.25,0.5) 少量h氛围 / [0.5,0.75) h浓厚无性行为 / [0.75,1] h浓厚伴性行为
DEFAULT_H_THRESHOLDS: Tuple[float, float, float] = (0.25, 0.5, 0.75)
# H 场景判定默认线（即 intimate 档位；与默认阈值同源，避免两处硬编码漂移）
_H_THRESHOLD = DEFAULT_H_THRESHOLDS[1]

# H 档位阈值配置项名（internals.hLevels.<名>，以整数百分比 0-100 书写）
H_LEVEL_PERCENT_KEYS: Tuple[str, str, str] = ("tension", "intimate", "explicit")


def resolve_h_thresholds(pj_config: object = None) -> Tuple[float, float, float]:
    """从项目配置读取 H 档位阈值（0-1 三点），缺失或非法时整组回退默认。

    配置键 internals.hLevels.{tension,intimate,explicit} 以整数百分比（0-100）
    书写，未配置某项时取该项默认值。三项须同时满足 0-100 且
    tension <= intimate <= explicit，否则**整组**回退默认并告警
    （避免半截生效造成档位错乱）。与既有配置读取约定一致：桩对象无 getKey
    时直接回退默认。
    """
    get_key = getattr(pj_config, "getKey", None)
    if get_key is None:
        return DEFAULT_H_THRESHOLDS
    percents: List[float] = []
    for name, default in zip(H_LEVEL_PERCENT_KEYS, DEFAULT_H_THRESHOLDS):
        raw = get_key(f"internals.hLevels.{name}", default * 100)
        try:
            pct = float(raw)
        except (TypeError, ValueError):
            LOGGER.warning(
                f"[h-levels] internals.hLevels.{name} 不是数字（{raw!r}），"
                "H 档位阈值整组回退默认"
            )
            return DEFAULT_H_THRESHOLDS
        if pct < 0 or pct > 100:
            LOGGER.warning(
                f"[h-levels] internals.hLevels.{name} 超出 0-100（{pct}），"
                "H 档位阈值整组回退默认"
            )
            return DEFAULT_H_THRESHOLDS
        percents.append(pct)
    if not percents[0] <= percents[1] <= percents[2]:
        LOGGER.warning(
            f"[h-levels] H 档位阈值须满足 tension <= intimate <= explicit，"
            f"当前 {percents}，整组回退默认 {DEFAULT_H_THRESHOLDS}"
        )
        return DEFAULT_H_THRESHOLDS
    return (percents[0] / 100.0, percents[1] / 100.0, percents[2] / 100.0)


def coerce_h_value(value: object, default: float = 0.0) -> float:
    """把 LLM 返回的 h 值规整为 0-1 浮点（区间 h 强度）。

    兼容布尔/数字/字符串等表示，越界值 clamp 到 [0,1]；无法解析返回 default。
    与旧布尔 h 缓存兼容：True→1.0，False→0.0。
    """
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes", "on", "是", "y"):
            return 1.0
        if s in ("false", "0", "no", "off", "否", "n", ""):
            return 0.0
        try:
            return max(0.0, min(1.0, float(s)))
        except ValueError:
            return default
    return default


def is_h_value(value: object, threshold: Optional[float] = None) -> bool:
    """判断区间 h 值是否应视为 h 场景（默认口径：h >= 0.5）。

    threshold 可显式传入项目配置解析出的判定线（resolve_h_thresholds 的
    intimate 项），不传时沿用固定默认 0.5（旧行为不变）。
    """
    return coerce_h_value(value) >= (_H_THRESHOLD if threshold is None else threshold)



def coerce_bool(value: object, default: bool = False) -> bool:
    """统一把多种配置写法转成 bool。

    与旧 BaseEngine._coerce_bool 兼容，并补充常见中英文开关：
    true/false、1/0、yes/no、on/off、是/否、y/n。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes", "on", "是", "y"):
            return True
        if s in ("false", "0", "no", "off", "否", "n", ""):
            return False
        return default
    return default


def extract_json_object(
    text: str,
    tag: str = "",
    filename: str = "",
    merge_code_blocks: bool = False,
) -> Optional[dict]:
    """从 LLM 返回文本中稳健提取一个 JSON 对象。

    统一处理 ``</think>``、Markdown 代码块、首尾垃圾字符、``{}`` 边界定位。
    供 ForGlobalPrompt / ForFileMetaData / ForBatchMetaData / ForPlotRouteMap 等
    元数据类后端复用，避免各后端 JSON 解析口径不一致。
    """
    if not text or not text.strip():
        if filename:
            LOGGER.debug(f"[{tag}] {filename} LLM 返回为空，跳过")
        return None

    if "</think>" in text:
        text = text.split("</think>")[-1]

    if "```" in text:
        from GalTransl.Utils import extract_code_blocks
        _lang_list, code_list = extract_code_blocks(text)
        if code_list:
            text = "\n".join(code_list) if merge_code_blocks else code_list[0]

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        LOGGER.debug(
            f"[{tag}] {filename} LLM 返回中未找到 JSON 对象，"
            f"原文前 200 字：{text[:200]}"
        )
        return None

    try:
        obj = json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        LOGGER.debug(
            f"[{tag}] {filename} JSON 解析失败：{e}，"
            f"原文前 200 字：{text[start:end+1][:200]}"
        )
        return None

    if not isinstance(obj, dict):
        LOGGER.debug(f"[{tag}] {filename} 解析结果不是 dict，实际类型：{type(obj).__name__}")
        return None
    return obj


def preprocess_jsonline_response(text: str, merge_code_blocks: bool = True) -> str:
    """预处理 LLM 返回的 jsonline 文本：去 think、合并/提取代码块、定位锚点、修引号。

    翻译轮与稀疏修复轮都应使用同一入口，避免“取第一个代码块 vs 合并代码块”的差异。

    空代码块（无任何命中内容）统一归一到空串：修复/检测轮以「输出空代码块」表达
    「本批无命中」，归空后 _warn_on_zero_found 告警不会把正常空块误报为格式异常；
    翻译轮遇空块本就按空响应报错，仅错误文案统一为「输出为空/被拦截」。
    """
    if not text:
        return ""
    result = text
    if "</think>" in result:
        result = result.split("</think>")[-1]
    if "```" in result:
        from GalTransl.Utils import extract_code_blocks
        _lang_list, code_list = extract_code_blocks(result)
        if code_list:
            merged = "\n".join(code_list) if merge_code_blocks else code_list[0]
            result = merged if merged.strip() else ""
        else:
            # 提取不到代码块时，若去除围栏/语言标签与空白后为空（如 ```jsonline\n```
            # 等残缺空块），视为空响应，避免残留围栏被当作「有内容但 0 命中」误告警
            residue = re.sub(r"```[\w]*", "", result).replace("```", "")
            if not residue.strip():
                result = ""
    sig_start = re.search(r"\b[a-z0-9]{3}\|\{\"id\"", result)
    if sig_start:
        result = result[sig_start.start():]
    from GalTransl.Utils import fix_quotes
    result = fix_quotes(result)
    return result


def decode_json_line_part(json_part: str) -> Optional[dict]:
    """容错解析单行 JSON 对象。

    优先严格 ``json.loads``；失败时从首个 ``{`` 起用 ``raw_decode`` 解析第一个
    JSON 值并忽略尾随垃圾，避免模型输出 ``</br>``、``；`` 等多余字符时丢句。
    """
    try:
        obj = json.loads(json_part)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    start = json_part.find("{")
    if start == -1:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(json_part[start:])
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def strip_chunk_suffix(filename: str) -> str:
    """剥离分批后缀 ``_<数字>``（如 ``file.txt.json_0`` -> ``file.txt.json``）。

    文件级/批次级元数据按原始文件名 id 存放，而翻译阶段文件可能被切成
    ``file_0`` 之类的分片。两处元数据解析都应先剥离后缀再匹配，
    避免分片文件拿不到剧情/批次背景。
    """
    m = re.match(r"^(.*)_\d+$", filename)
    return m.group(1) if m else filename


def metadata_key_candidates(filename: str) -> List[str]:
    """生成文件级/批次级元数据的键候选序列（新扁平化键优先，旧 basename 键回退）。

    元数据阶段按「输入相对路径 + 分隔符折叠为 ``-}``」的扁平化名存盘（与 pass3
    缓存命名同口径）；旧版本产物按 basename 存。读取侧按候选顺序命中：
    原样 → 剥 ``_N`` 分批后缀 → 还原 ``-}`` 分隔符后的 basename。
    子目录文件名本身含 ``-}`` 时还原可能有歧义，但该候选仅用于旧键回退、
    排在新键之后，不会覆盖新口径命中。
    """
    if not filename:
        return []
    candidates: List[str] = []
    stripped = strip_chunk_suffix(filename)
    for cand in (filename, stripped):
        if cand and cand not in candidates:
            candidates.append(cand)
    base = os.path.basename(stripped.replace("-}", os.sep)) if stripped else ""
    if base and base not in candidates:
        candidates.append(base)
    return candidates


def normalize_batch_intervals(
    raw_batches: object,
    filename: str,
    max_index: int,
    max_batches: int,
    tag: str = "BatchMetaData",
    min_batch_size: Optional[int] = None,
    max_batch_size: Optional[int] = None,
) -> List[dict]:
    """规整批次数组：清洗字段、裁剪并排序区间、重叠修复、长度约束（超长切分/过短合并）、最大批次数限制、间隙检测。

    把 ForBatchMetaData._normalize_meta 的区间处理逻辑收口为共享函数，供批次级
    元数据生成与多轮翻译分组复用，确保对脏数据/边界的处理行为一致。返回
    ``[{"区间":[lo,hi], "视角":str, "氛围":str, "h":float, "用词色彩":str}, ...]``，
    其中 ``h`` 为 0-1 浮点 h 强度（兼容旧布尔，True→1.0/False→0.0）。
    """
    if not isinstance(raw_batches, list):
        raw_batches = []

    batches: List[dict] = []
    for b in raw_batches:
        if not isinstance(b, dict):
            continue
        rng = parse_interval(b.get("区间", b.get("interval", None)))
        if rng is None:
            LOGGER.debug(f"[{tag}] {filename} 区间字段非法，已跳过：{b.get('区间', b.get('interval'))!r}")
            continue
        lo, hi = rng
        lo = max(1, lo)
        if max_index > 0:
            hi = min(hi, max_index)
        if hi < lo:
            continue
        batches.append(
            {
                "区间": [lo, hi],
                "视角": str(b.get("视角", b.get("perspective", "")) or ""),
                "氛围": str(b.get("氛围", b.get("atmosphere", "")) or ""),
                "h": coerce_h_value(b.get("h", b.get("H", False))),
                "用词色彩": str(b.get("用词色彩", b.get("tone", "")) or ""),
            }
        )

    batches.sort(key=lambda x: (x["区间"][0], x["区间"][1]))

    # 重叠修复：与相邻区间取并后的非重叠起点
    cleaned: List[dict] = []
    for b in batches:
        if not cleaned:
            cleaned.append(b)
            continue
        prev = cleaned[-1]
        cur_lo, cur_hi = b["区间"]
        prev_lo, prev_hi = prev["区间"]
        if cur_lo <= prev_hi:
            new_lo = prev_hi + 1
            if new_lo > cur_hi:
                LOGGER.warning(
                    f"[{tag}] {filename} 区间 [{prev_lo},{prev_hi}] "
                    f"与 [{cur_lo},{cur_hi}] 重叠，收缩后为空，已丢弃"
                )
                continue
            LOGGER.debug(
                f"[{tag}] {filename} 区间 [{cur_lo},{cur_hi}] "
                f"与 [{prev_lo},{prev_hi}] 重叠，收缩为 [{new_lo},{cur_hi}]"
            )
            b["区间"] = [new_lo, cur_hi]
        cleaned.append(b)

    # 超长区间标注：超过 max_batch_size 的区间不切分（保留自然边界），仅标注「区间过大」
    if max_batch_size and max_batch_size > 0:
        for b in cleaned:
            lo, hi = b["区间"]
            if hi - lo + 1 > max_batch_size:
                b["区间过大"] = True
                LOGGER.warning(
                    f"[{tag}] {filename} 区间 [{lo},{hi}] 行数超过 max_batch_size({max_batch_size})，"
                    f"已标注「区间过大」，翻译时该批次将整体发送"
                )

    # 过短区间合并：长度小于 min_batch_size 的区间，优先与「合并后不超过 max_batch_size
    # 且合并后总长最小」的相邻区间合并；找不到满足上限的相邻对则保留原区间并告警
    if min_batch_size and min_batch_size > 0:
        i = 0
        while i < len(cleaned):
            lo, hi = cleaned[i]["区间"]
            if hi - lo + 1 >= min_batch_size:
                i += 1
                continue
            options: List[Tuple[int, int]] = []
            if i > 0:
                prev_lo, _prev_hi = cleaned[i - 1]["区间"]
                options.append((hi - prev_lo + 1, i - 1))
            if i + 1 < len(cleaned):
                _nxt_lo, nxt_hi = cleaned[i + 1]["区间"]
                options.append((nxt_hi - lo + 1, i))
            options.sort(key=lambda o: (o[0], o[1]))
            best: Optional[Tuple[int, int]] = None
            for merged_len, target in options:
                if max_batch_size and max_batch_size > 0 and merged_len > max_batch_size:
                    continue
                best = (merged_len, target)
                break
            if best is None:
                LOGGER.warning(
                    f"[{tag}] {filename} 区间 [{lo},{hi}] 行数 {hi - lo + 1} 小于 "
                    f"min_batch_size({min_batch_size})，且合并将超过 max_batch_size，已保留原区间"
                )
                i += 1
                continue
            _merged_len, target = best
            if target == i - 1:
                cleaned[i - 1]["区间"][1] = hi
                LOGGER.debug(
                    f"[{tag}] {filename} 过短区间 [{lo},{hi}] 向左合并 → "
                    f"[{cleaned[i - 1]['区间'][0]},{hi}]"
                )
                del cleaned[i]
                i = max(0, i - 1)
            else:
                cleaned[i]["区间"][1] = cleaned[i + 1]["区间"][1]
                LOGGER.debug(
                    f"[{tag}] {filename} 过短区间 [{lo},{hi}] 向右合并 → "
                    f"[{lo},{cleaned[i]['区间'][1]}]"
                )
                del cleaned[i + 1]

    # 最大批次数限制：反复合并间距最小的两个相邻区间
    while len(cleaned) > max_batches:
        min_gap = float("inf")
        merge_idx = 0
        for i in range(len(cleaned) - 1):
            cur_lo, cur_hi = cleaned[i]["区间"]
            nxt_lo, nxt_hi = cleaned[i + 1]["区间"]
            gap = nxt_lo - cur_hi
            if gap < min_gap:
                min_gap = gap
                merge_idx = i
        merged = dict(cleaned[merge_idx])
        merged["区间"] = [merged["区间"][0], cleaned[merge_idx + 1]["区间"][1]]
        LOGGER.debug(
            f"[{tag}] {filename} 合并区间 "
            f"[{cleaned[merge_idx]['区间'][0]},{cleaned[merge_idx]['区间'][1]}] + "
            f"[{cleaned[merge_idx + 1]['区间'][0]},{cleaned[merge_idx + 1]['区间'][1]}] "
            f"→ [{merged['区间'][0]},{merged['区间'][1]}]"
        )
        cleaned[merge_idx] = merged
        del cleaned[merge_idx + 1]

    # 间隙检测：提示未覆盖的句子区间
    if not cleaned:
        LOGGER.warning(
            f"[{tag}] {filename} 无有效区间，全文（第 1～{max_index} 行）均无批次覆盖"
        )
    else:
        expected = 1
        gaps = []
        for b in cleaned:
            lo = b["区间"][0]
            if lo > expected:
                gaps.append((expected, lo - 1))
            expected = max(expected, b["区间"][1] + 1)
        if expected <= max_index:
            gaps.append((expected, max_index))
        if gaps:
            gap_desc = "、".join(
                f"第 {g[0]}～{g[1]} 行" if g[0] != g[1] else f"第 {g[0]} 行"
                for g in gaps
            )
            LOGGER.warning(
                f"[{tag}] {filename} 区间存在间隙：{gap_desc} 无批次覆盖。"
                f"这可能导致对应句子的翻译缺少批次级指导"
            )

    return cleaned

# 十进制数字字面量：拒下划线（int("1_000")=1000）等 Python 收而前端拒的写法
_DECIMAL_LITERAL_RE = re.compile(r"^[+-]?(\d+(\.\d+)?|\.\d+)([eE][+-]?\d+)?$")


def coerce_positive_int_strict(value: object, default: int) -> int:
    """把 yaml 手改值强制转为正整数，非法一律回退 default。

    守卫口径与桌面端阈值输入对齐：拒 bool、拒非数字、拒非整数
    （如 17.5，与前端 Number.isInteger 一致）、拒 <=0。
    """
    if isinstance(value, bool):
        return default
    if isinstance(value, str) and not _DECIMAL_LITERAL_RE.match(value.strip()):
        return default
    try:
        f = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(f) or not f.is_integer():
        return default
    val = int(f)
    return val if val > 0 else default


def select_paths_by_filter(
    paths: Iterable[str], file_filter: Optional[List[str]], tag: str = ""
) -> List[str]:
    """按 file_filter 宽松匹配挑选路径，保留原有顺序。

    匹配口径（宽松匹配，便于前端多选/路线化传入的各种写法）：
      1. 完整路径精确命中
      2. 文件名（basename，含扩展名）命中
      3. 去扩展名的文件名命中（如 "route_a" 匹配 "route_a.json"）
      4. 前三级未命中时按 NFKC 归一兜底——路线图等 LLM 产物可能把全角
         文件名规整成半角（如 "01_共通.json" vs 真实 "０１＿共通.json"）

    file_filter 为 None / 空时返回全部；未命中任何文件的过滤项记 warning 并忽略
    （不视为错误，避免因文件名写法差异导致整个任务中止）。
    """
    if not file_filter:
        return list(paths)

    all_paths = list(paths)
    path_set = set(all_paths)
    by_basename: dict = {}
    by_stem: dict = {}
    for path in all_paths:
        base = os.path.basename(path)
        by_basename.setdefault(base, path)
        by_stem.setdefault(os.path.splitext(base)[0], path)

    # NFKC 兜底索引：仅在有键未精确命中时才构建（first-wins）
    by_nfkc_base: dict = {}
    by_nfkc_stem: dict = {}
    nfkc_ready = False

    def _ensure_nfkc_index() -> None:
        nonlocal nfkc_ready
        if nfkc_ready:
            return
        nfkc_ready = True
        warned: set = set()
        for path in all_paths:
            base = os.path.basename(path)
            n_base = nfkc_fold(base)
            if n_base in by_nfkc_base and n_base not in warned:
                warned.add(n_base)
                LOGGER.warning(
                    f"{f'[{tag}] ' if tag else ''}"
                    f"存在 NFKC 归一后同名的文件，兜底匹配取先出现的：{n_base!r}"
                )
            by_nfkc_base.setdefault(n_base, path)
            n_stem = nfkc_fold(os.path.splitext(base)[0])
            by_nfkc_stem.setdefault(n_stem, path)

    seen: set = set()
    unmatched: List[str] = []
    for raw in file_filter:
        key = str(raw or "").strip()
        if not key:
            continue
        hit = None
        if key in path_set:
            hit = key
        elif key in by_basename:
            hit = by_basename[key]
        elif key in by_stem:
            hit = by_stem[key]
        if hit is None:
            n_key = nfkc_fold(key)
            _ensure_nfkc_index()
            hit = by_nfkc_base.get(n_key)
            if hit is None:
                hit = by_nfkc_stem.get(n_key)
            if hit is not None:
                LOGGER.debug(
                    f"{f'[{tag}] ' if tag else ''}"
                    f"NFKC 归一兜底命中：{key!r} -> {os.path.basename(str(hit))!r}"
                )
        if hit is None:
            unmatched.append(key)
            continue
        seen.add(hit)

    if unmatched:
        LOGGER.warning(
            f"{f'[{tag}] ' if tag else ''}file_filter 中有 {len(unmatched)} 项未匹配到任何文件，"
            f"已忽略：{', '.join(unmatched[:5])}"
        )
    # 按原顺序返回，保证下游文件顺序稳定
    return [p for p in all_paths if p in seen]
