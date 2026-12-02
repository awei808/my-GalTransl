# my-GalTransl 后端手册（GalTransl/）

本文件是后端（Python）架构与开发手册，与代码同目录维护。全局硬性规则见仓库根 `AGENTS.md`；前端见 `desktop/AGENTS.md`；dsh 预设见 `agents/AGENTS.md`。改动后端对外行为、新增模块或流水线阶段时，同步更新本文件对应行。

## 项目概述

GalTransl 是一个 Galgame（视觉小说）自动翻译工具，利用大语言模型（GPT-4、Claude、Deepseek、Gemini 等 OpenAI 兼容后端）和提示词工程进行翻译。版本号见 `GalTransl/__init__.py` 的 `GALTRANSL_VERSION`。通过多阶段流水线处理 name-message JSON 对，将日文原文翻译为中文（或其他目标语言）脚本，并支持字典、插件、校对审核、人名表、剧情路线图、语义复核、译文质量改进与统一问题修复等增强能力。程序本体不内置 Agent，Agent 能力通过 MCP 对外提供（官方外置 Agent 为 dsh）。

## 整体架构

项目采用「Python 后端 + Tauri 桌面壳」的 C/S 架构，四个层次自下而上：

```
┌─────────────────────────────────────────────────────────────┐
│  桌面壳 desktop/（Tauri 2 + Rust + SolidJS 前端）              │
│  · Rust：进程生命周期管理、ensure_backend_ready 拉起后端        │
│  · SolidJS：页面 UI，通过 HTTP 轮询与后端交互                  │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP REST（默认 http://127.0.0.1:12333）
┌──────────────────────────▼──────────────────────────────────┐
│  HTTP 服务层 GalTransl/server.py                             │
│  · ThreadingHTTPServer + 手写路由（非 FastAPI）               │
│  · 项目管理 / 任务调度 / 运行时状态 / 缓存读写 / 字典 / 人名表   │
│  · server_runtime.py：进程内运行时状态（进度、提示、错误）      │
└──────────────────────────┬──────────────────────────────────┘
                           │ run_job / JobSpec
┌──────────────────────────▼──────────────────────────────────┐
│  任务调度层 Service.py → Runner.py                           │
│  · JobSpec/JobState 数据类，run_job_async 编排任务生命周期      │
│  · 插件加载、代理池/令牌池/分割器初始化、日志 handler 挂载       │
└──────────────────────────┬──────────────────────────────────┘
                           │ doLLMTranslate()
┌──────────────────────────▼──────────────────────────────────┐
│  翻译流水线 GalTransl/Frontend/LLMTranslate.py               │
│  · 读文件 → 切 chunk → worker 协程池 → 逐 chunk 翻译 → 合并输出  │
│  └─ Backend/BaseEngine.py（API 客户端基类，OpenAI 兼容）        │
│      ├─ BaseTranslate.py（翻译轮流水线基类）                    │
│      │    └─ ForGalJsonTranslate ← 主翻译后端（多轮/单轮对话    │
│      │         │    可选，混入 Conversation.MultiRoundChatMixin）│
│      │         ├─ ForImproveTranslation（译文改进）             │
│      │         ├─ ForBRStation（换行修复）/ ForJPResidue（残留  │
│      │         │    日文修复）/ ForBanWordFix（用词修复）        │
│      │         └─ ForSemCheck / ForSemCheckAgain（语义复核，    │
│      │              标记疑似错误）/ ForFixRound（统一问题修复）  │
│      ├─ ForGlobalPrompt / ForFileMetaData / ForBatchMetaData  │
│      ├─ ForPlotRouteMap（剧情路线图）/ GenDic（GPT 字典生成）   │
│      └─ 共享模块：metadata.py / utils.py / context.py          │
└─────────────────────────────────────────────────────────────┘
```

- **后端**：Python 3.12+，`GalTransl/` 包，支持 CLI（`python -m GalTransl`）与服务端（`run_backend.py` → `server.py`）两种启动方式。
- **前端**：SolidJS（非 React），位于 `desktop/`，通过 Tauri 壳作为桌面应用运行，也可纯浏览器开发模式运行。
- **通信**：前端经 HTTP REST 与后端通信；后端以 `asyncio` 协程驱动翻译，任务通过 `threading.Event` 停止事件实现可取消。

## Python 代码风格规范

### 1. 导入

- 标准库和第三方库用 `import X`，项目本地用 `from GalTransl.X import Y`。
- 禁止通配符导入（`from X import *`），仅 `Loader.py` 历史遗留过一个，已修复。
- 导入写在文件顶部，模块文档字符串之后。标准库、第三方库、项目本地导入之间不用空行严格分组，但本地导入倾向靠后。
- 多个同层导入可写在一行：`import os, time, sys`。
- `__all__` 不强制，当前代码库未使用。

```python
# 正确
import os
from typing import List
from GalTransl import LOGGER
from GalTransl.CSentense import CSentense, CTransList

# 禁止
from GalTransl.CSentense import *
```

### 2. 命名

| 类型 | 惯例 | 示例 |
|---|---|---|
| 数据实体类 | `C` 前缀 + PascalCase | `CSentense`, `COpenAIToken`, `CProjectConfig`, `CTransList` |
| 抽象/基类/插件类 | PascalCase（无 `C` 前缀） | `BaseTranslate`, `GTextPlugin`, `GFilePlugin`, `RequestHealthMetrics` |
| 函数/方法 | snake_case | `load_transList`, `find_problems`, `build_httpx_proxy_kwargs` |
| 私有函数/方法 | 前导 `_` + snake_case | `_cache_get`, `_build_cache_key_for_tran`, `_is_windows_file_lock_error` |
| 模块级常量 | UPPER_SNAKE | `GALTRANSL_VERSION`, `CONFIG_FILENAME`, `_CACHE_APPEND_SUFFIX` |
| 私有成员变量 | 前导 `_` | `self._pre_src`, `self._lock` |
| 枚举成员 | 中文 | `词频过高`, `残留日文`, `字典使用` |

- 所有标识符必须用英文，不得使用拼音。注释可以用中文。

### 3. 类型注解

- 所有函数签名必须包含参数类型和返回类型注解。
- 使用 `typing` 模块的泛型（`List[str]`, `Dict[str, int]`, `Optional[X]`, `Tuple[A, B]`），不要求使用内置泛型（`list[str]`）。
- `from __future__ import annotations` 可用可不用，不强求统一。

```python
# 正确
def load_transList(json_path_or_list: Union[str, list]) -> Tuple[CTransList, list]:
    ...

async def run_galtransl(cfg: CProjectConfig, translator: str, stop_event: threading.Event | None = None) -> None:
    ...

# 错误——缺少类型
def run_job(spec, state=None, stop_event=None):
    ...
```

### 4. 文档字符串

- 公开类、公开函数必须有文档字符串。内部辅助函数不强求。
- 语言：中文为主，关键概念可中英双语（如插件系统）。
- 格式：Google 风格（`Args:` / `Returns:` / `Raises:`），不强制严格对齐。
- 模块级文档字符串：用简短的 `"""读取 / 处理配置"""` 或 `"""缓存机制"""`。

```python
def load_transList(json_path_or_list: Union[str, list]) -> Tuple[CTransList, list]:
    """
    从json文件路径、json字符串、json list中载入待翻译列表
    json格式为[{"name":xx/"names":[],"message/pre_src":"xx"},...]
    """
```

### 5. 字符串

- 常规字符串用双引号 `"`。
- 字典键、短字符串、内部含双引号的字符串可用单引号 `'`。
- 多行字符串/横幅用原始字符串 `r"""..."""`。
- f-string 优于 `.format()` 和 `%`。

```python
# 推荐
raise ValueError(f"无法解析JSON文件 {json_path_or_list}: {str(e)}")
LOGGER.info(f"{filename}: {str(len(trans_result_list))}/{str(len_trans_list)}")

# 可接受
cache_obj["proofread_dst"] = tran.proofread_zh
'None' if line_priv == "" else line_priv
```

### 6. 异常处理

- 必须用 `except Exception:`，**禁止裸 `except:`**（会吞掉 `KeyboardInterrupt` 和 `SystemExit`）。
- 捕获后要么重新 `raise`，要么记录日志后恢复。仅当确信无需处理时才 `pass`。

```python
# 正确
except Exception:
    LOGGER.error("代理 %s 无法连接", proxy.addr)
    return False, proxy

# 禁止
except:
    pass
```

### 7. 日志

- 统一使用 `LOGGER`（在 `GalTransl/__init__.py` 中定义），**禁止 `print()`**。
- CLI 横幅（`PROGRAM_SPLASH`）和版本信息是唯一允许 `print()` 的场景（在 `__main__.py` 中）。
- 日志级别：
  - `LOGGER.info()` — 关键状态（文件开始/完成、进度）
  - `LOGGER.debug()` — 详细诊断（每轮提示词、缓存命中细节）
  - `LOGGER.warning()` — 可恢复的问题
  - `LOGGER.error()` — 需要关注的失败

```python
# 正确
LOGGER.error(f"Error reading translation_guideline file {file_path}: {e}")
LOGGER.info(f"{filename}: {str(len(trans_result_list))}/{str(len_trans_list)}")

# 禁止
print(f"错误: 文件 '{input_filepath}' 未找到。")
```

### 8. async/await

- 所有 I/O 密集型函数必须用 `async def`。
- 同步入口函数通过 `asyncio.run()` 调用异步核心。
- 并发控制用 `asyncio.Semaphore`。
- 跨线程共享状态用 `threading.Lock`。

```python
# 取消安全的中断睡眠
async def _interruptible_sleep(self, seconds: float) -> None:
    remaining = seconds
    while remaining > 0:
        if self._is_stop_requested(self.pj_config):
            raise JobCancelledError()
        chunk = min(remaining, 0.5)
        await asyncio.sleep(chunk)
        remaining -= chunk
```

### 9. 注释

- 注释用中文。
- 解释性注释放在被解释代码上方或同行。
- **连续 `#` 注释不得超过 2 行**，禁止 3 行及以上的注释块。复杂逻辑应精简为一两句话，或拆到 docstring 中。
- **禁止装饰性分隔线**：不允许 `# ====`、`# ----` 等多行分隔符，用单行简短标题即可（如 `# 生命周期 / 状态管理`）。
- **docstring 精简**：优先一句概述，`Args:`/`Returns:` 仅在非显而易见的参数上保留。超过 6 行内容的 docstring 应检查是否可以缩写。
- 临时禁用代码用注释（而非删除），但不应长期保留。
- 不必写冗余注释（如 `# 递增 i`）；代码自解释优先。

```python
# 正确：最多 2 行，简洁
# 缓存JSON key映射：新key -> 旧key（用于兼容读取旧缓存）
_CACHE_KEY_COMPAT = {
    "pre_src": "pre_jp",
    ...
}

# 禁止：3 行连续注释
# 定义允许的字符集：英文字母、数字和标点符号
# string.punctuation 包含 !"#$%&'()*+,-./:;<=>?@[]^_`{|}~
# string.ascii_letters 包含 a-z 和 A-Z

# 禁止：装饰性分隔线
# ======================================================================
# 对外入口
# ======================================================================
```

### 10. 其他

- **`__slots__`**：轻量数据类可选择性使用以优化内存（如 `IfWord`, `CBasicDicElement`）。
- **dataclass**：较新的模块（`server_runtime.py`, `Service.py`）使用 `@dataclass`，老模块不用。新代码推荐 dataclass。
- **空行**：模块级定义之间空一行。类方法之间不强制空行。
- **条件判断**：`is True` / `is False` 仅在需要区分 `None` 时使用，一般直接写 `if proxy:` / `if not proxy:`。
- **比较**：`isinstance(x, dict)` 而非 `type(x) == dict`。

### 11. 测试

- 测试框架：`unittest`（非 pytest）。
- 异步测试：`unittest.IsolatedAsyncioTestCase`。
- 测试文件放在 `tests/` 目录，命名：`test_<功能>.py`。
- 测试方法命名：`test_<场景描述>`，snake_case，可较长。
- 方法签名加 `-> None` 返回注解。

```python
import unittest

class SplitChunkRuntimeIndexTests(unittest.TestCase):
    def test_runtime_index_is_global_when_source_has_no_index(self) -> None:
        json_list = [{"message": f"line-{i}"} for i in range(1, 7)]
        splitter = DictionaryCountSplitter(dict_count=3, cross_num=0)
        chunks = splitter.split(json_list, file_path="dummy.json")
        self.assertEqual(
            [getattr(t, "runtime_index", None) for t in chunks[0].trans_list],
            [1, 2, 3],
        )

if __name__ == "__main__":
    unittest.main()
```

## 主要模块及其职责（GalTransl/）

| 文件 | 职责 |
|---|---|
| `__init__.py` | 包入口：`LOGGER` 日志器、版本号（`GALTRANSL_VERSION`）、目录常量、`TRANSLATOR_SUPPORTED` 翻译器清单（每项 zh-cn/en 长描述 + `label`/`group`/`order` 展示元数据，经 `/api/translators` 下发，前端派生渲染）、`LANG_SUPPORTED` 语言表、启动更新检查线程 |
| `__main__.py` | CLI 入口：`argparse` 解析 `--project_dir/--translator/--debug-level/--language` 并调用 `Service.run_job()` |
| `server.py` | **HTTP REST 服务器**（`ThreadingHTTPServer`，默认 127.0.0.1:12333）。项目管理、任务调度、运行时状态、缓存/字典/人名表读写等全部端点；内含单页 Web UI（`INDEX_HTML`） |
| `server_search.py` | 检索层：缓存条目/原始脚本/字典词条/文件与批次元数据的只读检索（MCP 与 HTTP 共用） |
| `mcp_tools.py` | **MCP 工具层**：只读检索工具（含任务状态查询/模型探测等作业域查询、修复/改进报告读取 `get_fix_report`——端点优先、后端不可达回退读 `transl_cache/fix_report/latest.json`，以及字典读取 `read_glossary`，category 支持 gpt/pre/post）与写工具（路线图/元数据/项目字典/缓存条目跳检、备选交换与译文字段改写/提交任务/停止任务，`kind=write` 不下发 `read_only_hint`；当前清单以 `enabled_tool_defs()` 与 `/api/mcp-tools` 为准）。任务状态摘要与修复报告起止时间的 UTC 时间戳经 `_utc_text_to_local` 在输出层转本地时区 ISO 串（带偏移；存储仍 UTC，`_finished_within_seconds` 相对时间计算不受影响）。含 `write_route_map`（mermaid 校验+原子写）、`write_metadata`（原子写，kind 仅 filemeta/batchmeta；plotroute 必走 write_route_map；支持 items 批量多文件、整批预检含 H 门禁）、`read_glossary`/`write_glossary`（项目字典词条分页浏览与 upsert/delete，category=gpt/pre/post，原子写、保留注释与行尾、未登记文件自动登记对应清单、字段转义往返校验、不做整体覆盖）、`mark_skip_check`/`swap_alt_translation`（缓存条目改 skip_check 标志 / 交换 alt_dst 与 pre_dst，单条 index 或同文件批量 indexes；复用 server_cache 检测链路按 /cache/save 同口径重检，批量只读一次文件、只重检一次、只生成一份快照，改前快照、经 `/api/jobs` 与运行中/刚结束任务互斥、翻译运行中拒绝）、`update_translation_entry`（缓存条目直改可写译文字段 pre_dst/proofread_dst/alt_dst，与校对页 `EDITABLE_FIELD_KEYS` 同口径：新值 LF 归一、空串清空可选字段、同步清旧键 pre_zh/proofread_zh，单条 index+fields 或批量 entries[].fields，复用同一重检/快照/任务互斥链路，并经 `enforce_h_gate` 做写入门禁——批量下所有新文本汇总后一次校验，任一命中即整批拒绝）、H 硬门禁 `enforce_h_gate`（复用 `_resolve_cache_h_ranges` + H 词库；可经全局设置 `mcpHGateEnabled` 关闭；覆盖 4 个内容写入类写工具）。**project_dir 解析**：所有工具接受绝对路径或项目名称——名称优先查 `known_projects.json` 已登记项目（同名取最近使用，NFKC+casefold 容错，失效登记按「仍存在且是可识别项目」过滤），回退工作区根第一层目录扫描，找不到时列出两路来源的可用项目。**设置联动**：`mcpDisabledTools` 黑名单经 `enabled_tool_defs()` 过滤 tools/list 与心跳、`call_mcp_tool` 对禁用工具抛 `MCPToolDisabledError`（均实时读 app_settings.json）；`SERVER_INSTRUCTIONS` 由 `build_server_instructions()` 构建，工具计数/写工具清单随启用集合、H 条款随门禁开关联动。**L3 路径白名单**：写工具经 `_require_write_project_dir` 硬校验目标为可识别项目（存在 `config.inc.yaml`/`config.yaml`），只读工具经 `_attach_project_dir_warning` 附 `project_dir_valid` 告警不阻断。纯函数、不依赖 MCP 传输实现（0.6.0 起内置简易 agent 已移除，Agent 能力统一走 MCP） |
| `mcp_backend_client.py` | **MCP 后端 HTTP 客户端**（0.6.0）：作业域工具（提交/停止/任务状态查询/模型探测）经 HTTP 回到后端——`JobRegistry` 是后端进程内单例，MCP 是独立进程，import 只会拿到空壳。沿用 `GALTRANSL_API_TOKEN` 鉴权，`GALTRANSL_BACKEND_URL` 可覆盖基址；后端不可达时抛中文可读错误 |
| `known_projects.py` | 已知项目登记表（程序目录 `known_projects.json`）：后端在项目级 API 命中（`route_project_api` 入口）、项目创建（`/api/projects/init`）、任务提交（`JobRegistry.submit`）三处 best-effort 登记「项目名 → 绝对路径」（60s 节流 + 原子写 + 200 条上限）；MCP 独立进程离线读该文件按项目名解析 `project_dir`，不要求项目在工作区根下 |
| `server_runtime.py` | 运行时状态追踪：`RuntimeState`/`RuntimeRegistry`（服务端模式下每项目状态）、`RuntimeProgressCache`（缓存文件进度解析，retranslKey 感知）、9 阶段流水线定义与阶段映射 |
| `Service.py` | 任务调度服务层：`JobSpec`/`JobState` 数据类、`run_job_async()`/`run_job()`、取消（`JobCancelledError`）、错误日志（`error.log`，1MB 上限截断）、backend profile / prompt 覆盖注入 |
| `Runner.py` | 翻译运行编排器：`run_galtransl()` 挂载 job 日志 handler（线程过滤防并发重复）、插件加载（yapsy）、代理池/令牌池/分割器初始化、`start_time` 定时启动 |
| `plugin_loader.py` | 文本插件装载（服务端非任务路径复用）：`get_plugin_info_path()` 插件清单路径解析（与 Runner 共用）、`load_text_plugins()` 定位→装载→`gtp_init`（只文本插件、不调 `gtp_final`），按「项目目录 + 插件名单 + 配置文件/插件清单 mtime」进程级缓存。缓存重建/问题重检/构建输出据此与流水线同口径（缺插件会让检测跑在未规整文本上而虚报换行/标点类问题） |
| `Frontend/LLMTranslate.py` | **主翻译编排器**：`doLLMTranslate()` 读文件 → 切 chunk → worker 协程池（队列+哨兵）→ 单 chunk 翻译 → 后处理合并输出；`doLLMTranslSingleChunk()`；完整流水线入口（`llm_pipeline._run_full_pipeline`，支持 `internals.pipeline.steps` 自定义步骤，见「核心流水线」节）；自适应并发（`autoAdjustWorkers`） |
| `Backend/BaseEngine.py` | **所有 LLM 后端 API 客户端基类**：OpenAI 兼容客户端构建（多 token）、`ask_chatbot()`（流式/重试/429 退避/RPM 限制/API 调用日志）、`maxApiRetries` 尝试预算（默认 6，429 不计入）、思考参数路由、全局 RPM 限制、请求健康度统计；含引擎注册表 `ENGINE_REGISTRY`/`@register_engine`；结果预览统一入口 `push_result_preview(config, text)`（各后端解析成功后调一处，worker 归属由 server_runtime 按 WORKER_ID_CTX 解析；0 命中/0 采纳须经 `BaseSparseFixRound._push_no_hit_preview` 推一条说明（`note_only`，不覆盖真实结果），避免面板停留在上一批的陈旧内容；回显丢弃走 `_push_discarded_preview` 强制覆盖，避免已作废的命中留在面板） |
| `Backend/BaseTranslate.py` | **翻译轮流水线基类**（继承 BaseEngine）：`batch_translate()`、`_batch_translate_common()`、切批/动态句数调节、上下文恢复（`restore_context`）、译文归一化与缓存落盘 |
| `Backend/ForGalJsonTranslate.py` | **主翻译后端**（继承 BaseTranslate，混入 MultiRoundChatMixin）：对话模式可选（`gpt.chatMode`：multi 多轮对话 / single 单轮独立请求+`[history_result]` 上下文注入，单轮用专用提示词 `FORGAL_JSON_TRANS_PROMPT_SINGLE`；该键同时被修复/改进轮消费，见 `Backend/BaseFixRound.py` 行）、注入 FileMetaData/BatchMetadata/GlobalPrompt、H 词过滤；引擎 ID `ForGal-json-translate`（旧名 `ForGal-json-multi-chat` 经 `TRANSLATOR_ALIASES` 兼容） |
| `Backend/Conversation.py` | 多轮对话状态管理 Mixin（`MultiRoundChatMixin`）：按文件隔离的 conversations、历史裁剪、失败强制首轮标记，与翻译流程解耦 |
| `Backend/metadata.py` | 文件级/批次级元数据实体（`FileMetaData`/`BatchMetadata`）与缓存加载器 |
| `Backend/utils.py` | 共享纯工具：换行符检测、区间解析、批次规整（`normalize_batch_intervals`）、分批后缀剥离、元数据键候选序列（`metadata_key_candidates`：新扁平化键优先、旧 basename 键回退） |
| `Backend/context.py` | 全局提示词/路线图上下文装配（供 ForGalJsonTranslate/ForFileMetaData/ForBatchMetaData/ForPlotRouteMap 复用） |
| `Backend/ForGlobalPrompt.py` | 全局游戏分析（全文回退路径）：读压缩全文生成角色/剧情/风格，写 `pass0_cache/GlobalPrompt.json`；路线分析/全局汇总两后端继承其提示词装配与解析规整 |
| `Backend/ForFileMetaData.py` | 文件级元数据：逐文件生成角色/服装/剧情/标签，写 `pass1_cache/*.meta.json` |
| `Backend/ForBatchMetaData.py` | 批次级元数据：划分翻译区间并标注视角/氛围/H/用词色彩，写 `pass2_cache/*.batch.json` |
| `Backend/ForPlotRouteMap.py` | 剧情路线图：基于各文件剧情+用户大纲生成剧情路线，写 `pass0_cache/PlotRouteMap.json` |
| `Backend/ForRouteAnalysis.py` | 路线分析：按路线图「文件归属」逐路线生成局部游戏分析分片 `pass0_cache/route_analysis/<路线名>.json`（路线名安全化、分片按文件范围复用、并行+取消传播；单路线输入超 `internals.globalanalysis.maxRouteInputChars` 时按文件分块依次分析并本地合并），继承 ForGlobalPrompt |
| `Backend/GenDic.py` | GPT 字典自动化构建：terms（本地提取词表逐词翻译）/ llm（AI 全权提取）/ segments（分词+集合覆盖采样）三模式，生成「项目GPT字典-生成.txt」；AI 标注「疑似H」的术语另存「项目GPT字典-生成_h.txt」并登记 gpt.dict（按文件名 `_h` 归类为 h 场景字典，仅 H 场景批次注入；「疑似非术语」仍为主文件 `//` 注释停用，旧版 `//` 行中的疑似H 自动迁移）；批次级断点续跑分片缓存 `transl_cache/gendic_cache/`（指纹含完整请求文本+模型名，forceRegenDic 跳过复用） |
| `Backend/ForGlobalAnalysis.py` | 全局分析汇总：融合各路线分析分片（+路线图 mermaid/节点剧情）为全量 `GlobalPrompt.json`（schema 与全文回退路径一致），继承 ForGlobalPrompt |
| `Backend/ForImproveTranslation.py` | 整文件翻译后评估译文，对可改进句生成备选译文（`alt_dst`），校对页一键交换 |
| `Backend/ForBRStation.py` | 仅对「换行位置异常」句子生成备选译文（`alt_dst`），校对页一键交换 |
| `Backend/ForJPResidue.py` | 对「残留日文」问题译文对照原文生成备选译文（`alt_dst`），校对页一键交换 |
| `Backend/ForBanWordFix.py` | 对「用词不当」问题译文对照原文与问题生成备选译文（`alt_dst`），校对页一键交换 |
| `Backend/ForSemCheck.py` | 语义差异检测：逐句对照原文与译文，仅将语义极大差异的句子标记为「疑似错误」（`suspected_error`），不改译文 |
| `Backend/ForSemCheckAgain.py` | 对已标记「疑似错误」的句子逐句二次复核，剔除误报（可接受的译文会被取消标记） |
| `Backend/ForToneCheck.py` | 词语色彩一致性检查：按批次区间「用词色彩」标注（缺失时回退原文语气）标记色彩明显偏离的句子（`tone_issue`），不改译文 |
| `Backend/ForToneCheckAgain.py` | 对已标记「词语色彩不一致」的句子逐句二次复核，剔除误报 |
| `Backend/ForVerboseCheck.py` | 节奏冗长检测：标记信息量未增加却被同源二译（同一原文成分被两处译出）或无源增补（原文没有的动作/心理/因果/时机/评价）撑大的句子（`verbose_issue`），不改译文；判据为「候选入口 → 否决筛查 → 删除测试」，reason 三选一（同源二译/无源增补/跨行重复）；与「节奏单一」启发式互补 |
| `Backend/ForVerboseCheckAgain.py` | 对已标记「节奏冗长」的句子做否决式二次复核（核实首轮理由是否成立，不重新检测、不新增条目），剔除误报 |
| `Backend/ForFluencyCheck.py` | 中文通顺检测：继承 `ForSemCheck`，首轮先经 `fluency_rules` 规则初筛（轻动词冗余/判断句冗赘/搭配冲突/虚词堆叠），再把候选句送 AI 判定是否符合现代汉语自然表达（`fluency_issue`，问题类型「中文不顺」），reason 为 `类别：「原片段」→「建议片段」(依据:…)`；覆写证据校验（建议片段不要求出现在 dst，但须非空、不同于原片段且最多比原片段多 2 字）；目标语言非中文自动禁用；初筛后候选稀疏，恒按固定句数分批 |
| `Backend/ForFluencyCheckAgain.py` | 对已标记「中文不顺」的句子做否决式二次复核（keep 语义），keep 的保留并沿用首轮 reason 格式，剔除可接受译文（角色口癖、正当强调、H 场景拟声/断续/露骨用词）的误报 |
| `Backend/ForNgramCheck.py` | **0.8.0 起整文件已注释下线**（0.7.0 起入口已下线：前端选项/后处理白名单/流水线步骤/问题类型目录/配置模板键均已移除；0.8.0 将本文件与 `ngram_rules.py` 的实现整文件注释保留备查，恢复时去掉每行 `# ` 前缀）。原功能：本地 n-gram 语域检测（`ngram_issue`，问题类型「语域异常」）：**不继承 BaseDetectRound**（纯本地统计零 API 成本，无需令牌池），实现与后处理分支同签名的 `batch_translate`/`shutdown`；消费 n-gram 分层索引逐句打语域分，低于 `gpt.ngramThreshold` 标记（reason 为 `语域分 X 低于阈值 Y`），阈值留空=观察模式（只打分日志不标记、不清旧标记）；索引缺失/损坏或目标语言非中文自动跳过；与 ForFluencyCheck **解耦**——互不调用、互不喂养候选（交叉印证统计函数 `llm_postprocess._log_ngram_fluency_crosscheck` 0.8.0 已一并注释下线） |
| `Backend/BaseDetectRound.py` | **检测/复核轮公共基类**：令牌池降级、单轮批次循环、稀疏命中解析、keep 复核解析、整批回显重试、预览推送、批次划分（首轮默认按 `pass2_cache` 批次级元数据区间分批，`internals.detect.batch_from_metadata` / `..._max_sentences`；无元数据、句子无行号或行号与区间不匹配时回退 `_batch_size_keys` 固定句数，复核轮恒固定句数；子目录扁平化名的 basename 兜底在此收口）与批次大小配置链全部收口于此；复核轮输入附带命中句前后上下文（同 `gpt.fixIncludeContext`/`gpt.fixContextLines`，首轮按连续区间分批不附带）；稀疏/复核两解析路径带锚点↔id 配对校验（`_build_sig_of`，sig_list 经 `_judge_batch` 透传，锚点不匹配判定行整行丢弃、复核行按未回复走 fail-safe；`quality["anchor_mismatch"]` 达 `_is_echo_response` 门槛判 `anchor` 异常，经 `_anchor_retry_hint` 追加纠正提示重试一次、仍异常整批作废）。新增检测后端只需声明类属性（`_marker_attr`/`_issue_label`/`_prompt_pair`/`_batch_size_keys`/`_round_kind`/`_parse_mode`/`_placeholder_reasons` + 日志措辞；复核轮另需 `_echo_retry_enabled=False` 与 `_extra_problem_attr`）并按需覆盖 5 个钩子（`_prepare_round`/`_prepare_file_context`/`_build_batch_user_content`/`_log_batch_skipped`/`_summary_suffix`），勿再整段复制 batch_translate |
| `Backend/BaseFixRound.py` | 稀疏修复轮基类（`BaseSparseFixRound`）+ 按问题类型修复轮基类（`BaseProblemFixRound`）：筛选/分桶/稀疏解析/错误上报公共逻辑；`_parse_fix_response` 带**锚点↔id 配对校验**（`_build_sig_of` 消费 `_build_input_jsonlines` 的 sig_list，锚点不匹配输出行整行丢弃、计入 found_count 触发退化告警；无锚点行与未传 sig_list 不校验）与**相邻句串行守卫** `_neighbor_serial_hit`（better 与前后邻句译文/原文去空白 SequenceMatcher ratio ≥ `_serial_guard_ratio`（默认 0.8，None 关闭）判串行丢弃，兜底锚点与 id 都对而内容是相邻句改写的残余；与本句原文相同的邻句整句跳过、任一侧去空白 <6 字的超短文本跳过该侧比较，防重复台词/标点差异误拦）；问题修复轮在输入最前附带问题句前后上下文（`gpt.fixIncludeContext` 默认开 / `gpt.fixContextLines` 默认前后各 4 句，`_build_problem_context_block` 沿 prev/next_tran 链构建、排除批内句去重、无哈希锚点不参与解析；改进轮不附带）；对话模式跟随 `gpt.chatMode`（multi=文件级共用会话仅首轮发完整模板，single=每批独立完整请求、不建立/不回写会话） |
| `Backend/ForFixRound.py` | 统一问题修复：按所选问题类型组合修复译文（多类可并行），每类按对应修复指令生成备选译文；输入模式自动推导（含需对照原文的类型即用译文+原文，否则仅译文） |
| `Backend/Prompts.py` | 所有提示词模板常量（翻译/校对/GenDic/FileMeta/BatchMeta/Global）与 H 词敏感词表 |
| `COpenAI.py` | `COpenAIToken`（API 密钥+端点）、`COpenAITokenPool`（带延迟追踪的负载均衡池）；历史遗留的 Sakura 端点队列代码已不可达 |
| `ConfigHelper.py` | `CProjectConfig`（项目配置封装）、`CProxyPool` 代理池、`initDictList`/`loadConfigFile`、httpx 版本兼容的代理参数 |
| `CSentense.py` | **核心数据模型**：`CSentense`（单句）、`CTransList`（列表别名），含 `pre_zh` 别名等 |
| `CSplitter.py` | 输入分割/输出合并：`DictionaryCountSplitter`/`EqualPartsSplitter`/`InputSplitter`/`OutputCombiner`/`DictionaryCombiner` |
| `Loader.py` | `load_transList()` 将 JSON（文件/字符串/列表）载入 `CTransList` 并链接前后句上下文 |
| `CSerialize.py` | 序列化输出：`update_json_with_transList`/`save_transList_to_json_cn` |
| `Cache.py` | 翻译缓存：`save_transCache_to_json`/`get_transCache_from_json`、`.append.jsonl` 增量合并（`compact_cache_append_logs`）、原子写入 |
| `Dictionary.py` | 字典系统：`CNormalDic`（译前/译后替换，条件规则）、`CGptDict`（GPT 字典）、`CBasicDicElement` 等 |
| `Name.py` | 人名替换表（CSV/XLSX）提取、加载、导出；`extract_names_from_dir`/`load_name_table`/`dump_name_table_from_chunks` |
| `Problem.py` | 质量检查：`find_problems()` 逐句检测并写入 `tran.problem` 属性。`problem` 为「半角逗号分隔的类型列表」，细节文本统一经 `normalize_problem_detail()` 把半角逗号转全角（前端 `lib/problems.ts` 的 `problemTypesOf` 与后端 `_filter_problem_by_types` 均按半角逗号切分，不归一会切出伪类型名） |
| `fluency_rules.py` | 中文通顺检测的规则初筛（纯数据结构，不产生标记）：A 轻动词冗余 / B 判断句冗赘 / C 搭配冲突 / D 虚词堆叠；`find_fluency_candidates()` 返回候选句与分类计数，作为 `ForFluencyCheck` 首轮送 AI 的召回上限（未复核命中不会进入问题列表）；规则/词表可独立迭代 |
| `ngram_rules.py` | **0.8.0 起整文件已注释下线**（0.7.0 起入口已下线；0.8.0 实现整文件注释保留备查，恢复时去掉每行 `# ` 前缀）。原功能：n-gram 语域评分核心（纯函数模块，与 `tools/ngram_scorer.py` 共用避免口径分叉）：char 级 1-3 gram 分层索引 IO + 打分数学（`score = mean_n(log P_pos − λ·log P_bg)`，桶内按层权重 add-α 混合）；分层路由由索引元数据里的 role 快照驱动（建索引时从 weights.json 固化，运行时不依赖 weights.json；baseline 层不参与打分）；`find_ngram_flagged()` 供 ForNgramCheck 消费；索引由 `tools/ngram_scorer.py --build-index` 产出（`n-gram-origin/_corpus/ngram_index/`），分离度报告 `--report separation` 做零标注校准（阈值/λ/tier2_acg 权重证据）；人工金标走 `tests/ngram_gold_sample.py`（从真实项目 pass3_cache 盲标采样，含重复句一致性自检）；`tests/ngram_revision_pairs.py` 从 `transl_cache/.snapshots` 还原人工修订成对集（排除称呼/术语/错译类）；`tests/ngram_gold_eval.py` 为多指标对比台（AUC / 成对准确率 / 误标预算三张表，外部分数按 `text→score` JSONL 接入，可在隔离环境离线打分）；金标文件 `tests/fixtures/ngram_gold_set.json` 是本地数据（含作品译文，已 gitignore），缺失时相关 fixture 测试自动跳过 |
| `GTPlugin.py` | 插件基类：`GTextPlugin`（before/after_src_processed、before/after_dst_processed）、`GFilePlugin`（load/save） |
| `TextCompressor.py` | 文本无损压缩器，压缩全文供全局分析并校验完整性（`verify_compression`） |
| `DataValidator.py` | 统一数据校验：输入/压缩/LLM 响应/元数据/输出五层校验（`validate_input_json`/`validate_global_prompt` 等） |
| `TerminalOutput.py` | 终端进度条封装：`terminal_progress`、`NullProgressBar`、`should_print_translation_logs` |
| `ApiLogger.py` | API 调用结构化日志（`api_calls.log`），异步 writer，TraceID 串联请求/响应 |
| `AppSettings.py` | 应用级设置（`app_settings.json`）：`printTranslationLogInTerminal`/`maxConcurrentJobs`/`writeApiCallLog`/`writeFrontendLog`/`mcpHGateEnabled`（MCP H 门禁开关）/`mcpDisabledTools`（禁用工具名黑名单）——MCP 独立进程经 `resolve_app_dir()` 读同一份文件。`save_app_settings` 是该文件唯一写路径且为**整份覆写**（缺键/null 回落默认值），故它统一留痕：有变更记 INFO、请求未携带却被改动记 WARNING（护栏，见端点表 PUT 说明） |
| `DefaultProjectConfig.py` | 新项目的默认 `config.yaml` 模板内容（字符串常量） |
| `backend_security.py` | 后端 HTTP 安全策略：CORS 源白名单、`GALTRANSL_API_TOKEN` Bearer 鉴权（写端点可选）、路径穿越防护纯函数 |
| `i18n.py` | 多语言文本表（zh-cn/en）：`get_text()`/`GT_LANG` |
| `Utils.py` | 通用工具：读翻译规范文件、正则提取、标点/语言检测、换行处理 |
| `yapsy/` | 第三方插件框架（bundle 在此），`PluginManager` 定位/加载/激活插件 |

## 核心流水线（ForGal-full-pipeline，9 阶段）

`translator: "ForGal-full-pipeline"` 自动串联以下阶段（`server_runtime.PIPELINE_STAGE_NAMES` 共 9 阶段，前端"流程完成情况"按此显示；`_run_full_pipeline()` 按 `pipeline_stages.PIPELINE_STAGES` 清单顺序调度）：

| 阶段 | 名称 | 说明 | 产物 |
|---|---|---|---|
| 0 | 输入数据校验 | `DataValidator.validate_input_json` 逐文件校验 | — |
| 1 | 文本无损压缩 | `TextCompressor` 压缩全文并校验完整性 | — |
| 2 | 构建术语表 | `GenDic` 生成 GPT 字典（已有非空字典可跳过） | 项目根「项目GPT字典-生成.txt」 |
| 3 | 生成文件级元数据 | `ForFileMetaData` 逐文件（可生成称呼映射 `address_map`，开关 `internals.forfilemeta.address_map`）；非空行数 < `internals.pipeline.metaMinLines`（默认 20，0=不跳过）的文件跳过不生成 | `transl_cache/pass1_cache/*.meta.json` |
| 4 | 剧情路线图 | `ForPlotRouteMap` 基于各文件剧情+大纲 | `transl_cache/pass0_cache/PlotRouteMap.json` |
| 5 | 生成全局游戏分析 | **路线分片汇总**：`ForRouteAnalysis` 按「文件归属」逐路线分析（分片可复用，并行 `internals.globalanalysis.routeParallelism`）→ `ForGlobalAnalysis` 融合分片产出全量分析；路线图缺失/mermaid 为空/划分不出任何可分析路线时回退 `ForGlobalPrompt` 全文分析；覆盖缺口（未归属文件）合成为「未归属文件」独立分片继续分片汇总，路线数超 `internals.globalanalysis.maxRoutes` 仅软告警不阻断 | `pass0_cache/route_analysis/*.json` 分片 + `pass0_cache/GlobalPrompt.json` |
| 6 | 划分翻译区间 | `ForBatchMetaData` 批次+视角/氛围/H（0-1 浮点强度）标注；行数阈值同阶段 3 | `transl_cache/pass2_cache/*.batch.json` |
| 7 | 翻译执行 | `ForGalJsonTranslate` 翻译（对话模式 `gpt.chatMode`：multi 多轮 / single 单轮） | `transl_cache/pass3_cache/*.json` → `gt_output/` |
| 8 | 译文质量改进 | 按 `common.gpt.afterTranslation` **有序数组**依次执行后处理项：improve / brfix / jpfix / banfix / semcheck / semcheckagain / tonecheck / tonecheckagain / verbosecheck / verbosecheckagain / fluencycheck / fluencycheckagain / fix（fix 为 `{fix: {types: [...], injectProblem}}` 对象条目；types 支持问题类型名或序号（1-N，与 `/api/problem-types` 目录顺序一致）；旧 improve/brfix 字符串格式仍兼容；tonecheck/tonecheckagain 的色彩基准为**软依赖**——优先批次区间「用词色彩」标注，无批次元数据/区间不相交/色彩字段全空时回退对照 `src` 原文语气，不再跳过；verbosecheck/verbosecheckagain 为可选冗长质检、fluencycheck/fluencycheckagain 为可选通顺质检（规则初筛后送 AI），默认链均不启用；ngramcheck 已于 0.7.0 下线，配置中残留会被当未知条目告警忽略），同一后端允许多次出现（不去重，如多个不同类型组合的 fix 依次执行），逐文件生成备选译文或疑似错误/色彩/冗长/通顺标记 | `transl_cache/*.json` 的 `alt_dst` / `suspected_error` / `tone_issue` / `verbose_issue` / `fluency_issue`（`ngram_issue` 为已下线功能的遗留字段，仅透传兼容）字段 |

各阶段均可按缓存产物是否已存在而跳过（`internals.pipeline.forceRegen*` 与 `internals.globalanalysis.forceRegenRouteAnalysis` 可强制重生成）。元数据两阶段（3/6）另有行数阈值跳过：非空行数 < `internals.pipeline.metaMinLines`（默认 20）的文件不调用 AI、不写元数据产物，判定口径为 `metadata.count_nonempty_lines`（与前端进度分母同口径）；后端 `_run_meta_worker_pool` 返回 `MetaPoolResult` 单独汇报该类跳过，交叉验证与前端文件进度面板（`meta_min_lines`）按「已跳过」处理，避免误报缺失。独立引擎（`ForGlobalPrompt`/`ForRouteAnalysis`/`ForGlobalAnalysis`/`ForPlotRouteMap`/`GenDic`/`ForFileMetaData`/`ForBatchMetaData`/`ForImproveTranslation`/`ForBRStation`/`ForJPResidue`/`ForBanWordFix`/`ForSemCheck`/`ForSemCheckAgain`/`ForToneCheck`/`ForToneCheckAgain`/`ForVerboseCheck`/`ForVerboseCheckAgain`/`ForFluencyCheck`/`ForFluencyCheckAgain`/`ForFixRound`/`dump-name`/`show-plugs`）也可单独作为 `translator` 运行。

### 自定义流水线步骤（internals.pipeline.steps，低代码有序列表）

- **权威性**：配置**有效**（解析出 ≥1 个有效步骤）即权威——完全决定阶段组成与执行顺序，各 `enable*` 开关不再生效（两者并存时 resolve 阶段 WARNING + runtime notice）；配置缺省、非列表或无有效条目时回退默认阶段顺序，`enable*` 开关照旧生效（旧项目零迁移；权威标志由 `_run_full_pipeline` 解析一次挂 `projectConfig.pipeline_steps_custom`）。
- **条目语法**（与 `gpt.afterTranslation` 条目同构，解析收口在 `pipeline_stages.resolve_pipeline_steps`，字符串条目规范化为小写去空白；裸字符串 `fix` 无效，须为对象条目）：阶段 key 字符串（`improve` 为宏=展开 `gpt.afterTranslation` 链执行）；或 AI 初步处理后端条目（字符串 key 或 `{fix: {types, injectProblem}}` 对象，作为**顶层步骤**在指定位置执行，复用 `run_improve_stage` 机制、令牌池走 afterTrans 槽位）。同一后端允许多次出现（如两个不同类型组合的 fix；完全相同的译后条目重复出现会告警——断点分组相同，第二遍被标记直接跳过）。
- **断点标记分组**：顶层译后步骤按条目规范化键（`_aftertrans_canonical`）短哈希独立分组（`aftertrans_cache/<文件名>.<group_id>.json`），不同 fix 组合的标记互不冲突；improve 宏保持旧版标记文件名（`<文件名>.json`），既有项目断点续跑不受影响。
- **校验告警**（不阻断）：译后步骤位于 translate 之前或本流水线无翻译阶段（无译文/problem 可处理）、高成本阶段（含 improve 宏）重复出现、完全相同译后条目重复出现、`steps` 有效但存在显式 `false` 的 `enable*`。
- **依赖判定**：`plot_route` 依赖改为查运行期 `executed` 集合（而非 enable 开关），兼容自定义顺序下 `file_meta` 被移出的场景。
- **前端**：项目设置页「翻译后端-完整流水线」的「流水线阶段顺序」卡片与新建向导用数字框编辑器（`PipelineStepsEditor`）编辑，保存时写 `steps` 并同口径同步 `enable*` 键（旧版本程序回滚兼容）；「自定义 AI 初步处理步骤」分组仅展示/排序/移除配置文件手写的译后步骤，不在 UI 新增。
- **fix 的 types 序号**：问题类型支持名称或序号（1 起，按 `/api/problem-types` 目录顺序，真源 `ConfigHelper.PROBLEM_TYPE_CATALOG_ORDER`，与枚举 value 在部分类型处不同）。
- `/api/pipeline-stages` payload 增量含 `default_steps`（默认顺序，供客户端兜底）；`server_runtime.PIPELINE_STAGE_NAMES` 9 格仍为前端「流程完成情况」的逻辑格（译后步骤上报 `AI初步处理-xxx` 前缀映射到第 9 格）。

## 关键依赖项（Python）

完整清单以 `requirements.txt` 为准，此处仅列理解架构所需的关键项：

- `openai`（`AsyncOpenAI`，核心 LLM 调用）+ `httpx`/`httpx-aiohttp`（异步传输，可选 `pyreqwest` 高性能 transport）
- `PyYAML`（项目配置解析）、`orjson`（高速 JSON 读写）、`tenacity`（异步重试）
- `tiktoken` / `vaporetto` / `budoux`（分词与 token 计数）、`fasttext-predict`（语言检测）、`opencc`（简繁转换）
- `openpyxl`（人名表 `.xlsx`）、`colorlog` / `alive-progress`（终端日志与进度条）
- `mcp` / `playwright` 仅 MCP 调试脚本（`desktop/scripts/tauri_webview_mcp.py`）专用，非运行时必需

## 数据模型概览

### CSentense（GalTransl/CSentense.py）

单句翻译单元的核心字段（`CTransList` 为 `List[CSentense]` 别名）：

| 字段 | 说明 |
|---|---|
| `index` / `runtime_index` | 源文件中的行号 / 运行时全局序号 |
| `name` / `speaker` | 说话人姓名 / 展示角色名 |
| `pre_src` / `post_src` | 原文 / 预处理后原文 |
| `pre_dst` / `post_dst` | 原始译文 / 后处理后译文（`pre_zh` 是 `pre_dst` 的兼容别名） |
| `proofread_dst` / `proofread_zh` | 校对后译文 |
| `trans_by` / `proofread_by` | 翻译/校对所用模型名（失败时带 `(Failed)` 标记） |
| `problem` | 问题检测结果（`Problem.py` 写入） |
| `trans_conf` / `doub_content` / `unknown_proper_noun` | 置信度/存疑内容/未知专有名词 |
| `prev_tran` / `next_tran` | 前后句链接（上下文恢复用） |
| `pre_jp` / `post_jp` | 历史兼容别名（`pre_src`/`post_src`） |

### CProjectConfig（GalTransl/ConfigHelper.py）

| 字段 | 说明 |
|---|---|
| `projectConfig` | 解析后的 YAML 配置 dict |
| `projectDir` / `inputPath` / `outputPath` / `cachePath` | 项目根 / `gt_input` / `gt_output` / `transl_cache`（兼容旧 `json_jp`/`json_cn`） |
| `keyValues` | `common` 段拍平后的配置（`getKey()` 读取） |
| `select_translator` | 本次选择的翻译引擎 |
| `pre_dic` / `post_dic` / `gpt_dic` | 译前/译后/GPT 字典实例 |
| `tPlugins` / `fPlugins` | 文本插件/文件插件列表 |
| `tokenPool` / `proxyPool` | 令牌池/代理池 |
| `input_splitter` / `output_combiner` | 分割器/合并器 |
| `bar` | 进度条对象 |
| `non_interactive` | 服务端模式标志（前端启动时为 True） |
| `runtime_project_dir` / `config_name` | 运行时项目路径 / 真实配置文件名 |
| `global_prompt` / `file_metadata` | 流水线产物注入（供后端读取） |
| `stop_event` | 停止事件（线程安全取消） |
| `runtime_workers_*` / `active_workers` | 并发 worker 运行时状态 |

### JobSpec / JobState（GalTransl/Service.py）

- **JobSpec**：`project_dir`、`translator`、`config_file_name`、`job_id`、`backend_profile`、`backend_profile_data`、`prompt_template_overrides`（按 translator 键控的 system/user prompt 覆盖）
- **JobState**：`job_id`、`status`（pending/running/completed/cancelled/failed）、`success`、`error`、`gendic_added_entries`/`gendic_duplicated_entries`、`created_at`/`started_at`/`finished_at`

### RuntimeState（GalTransl/server_runtime.py）

服务端模式下每项目一个，供前端 `/runtime` 轮询：`stage`/`stage_index`/`stage_total`（9 阶段）、`current_file`/`current_batch`/`batch_total`、`workers_active`/`workers_configured`、`translation_speed_lpm`（1 分钟窗口速度）、`latest_prompt_preview`/`translation_previews`（实时提示词/译文预览；译文预览由各后端经 `BaseEngine.push_result_preview` 统一写入，按 worker_id 分板块、非 worker 上下文写公共 key "-1"；0 命中/0 采纳的说明性预览走 `note_only=True`，同板块已有真实结果时不覆盖（避免低频命中被说明文案刷掉）；流水线各阶段经 `_stage_begin`（阶段 7 翻译同样走该入口）调 `reset_runtime_previews()` 清空上一阶段预览快照（translation_previews / preview_note_keys / prompt_previews / ttft_states / latest_prompt_preview，不清 file_totals / meta_min_lines / progress_sealed），否则残留的 worker 板块会遮蔽写 "-1" 的阶段（剧情路线图、全局分析））、`ttft_states`（各 worker 流式首字延迟状态与预览，前端 TTFT 状态灯）、`recent_errors`/`recent_successes`（环形队列）、`notices`（一次性用户提示，前端 toast 后清除）。

### 缓存条目（CacheEntry）

缓存文件（`transl_cache/pass3_cache/*.json`）中每条 JSON 的核心字段：`index`、`name`、`pre_src`、`post_src`、`pre_dst`、`proofread_dst`、`trans_by`、`proofread_by`、`problem`、`post_dst_preview`，以及内部键 `__cache_key`（前句+当前句+后句上下文三元组，带 index 前缀区分同文不同位置）。译文质量改进/问题修复阶段（improve/brfix/jpfix/banfix/fix）会在条目上追加 `alt_dst`（备选译文，与主译文不同才落盘），校对页可一键交换；semcheck/semcheckagain 会写入 `suspected_error`（疑似错误标记，复核通过后移除）；tonecheck、verbosecheck、fluencycheck 及其 Again 复核轮分别写入 `tone_issue`、`verbose_issue`、`fluency_issue`（复核撤销后移除）；`ngram_issue` 是 0.7.0 下线的 n-gram 语域检测遗留字段（不再写入、不再认领问题，仅随缓存透传以兼容旧项目）。

## API 接口文档（唯一归属）

> 前端调用封装与 Tauri IPC 命令见 `desktop/AGENTS.md`；本表是端点定义的唯一归属，前端文档不复制。

### 基础约定

- **基址**：`http://127.0.0.1:12333`（`run_backend.py` 可 `--port` 指定；Tauri 托管态由 `ensure_backend_ready` 动态覆盖）
- **实现**：`GalTransl/server.py` 基于标准库 `http.server`（`ThreadingHTTPServer` + 手写路由），非 FastAPI
- **项目 ID**：`encodeProjectDir(绝对路径)` → urlsafe Base64，作为 URL 路径段（`/api/projects/:id/...`）
- **请求体**：JSON（`Content-Type: application/json`）
- **鉴权**：默认不启用；设置环境变量 `GALTRANSL_API_TOKEN` 后，写端点（POST/PUT/DELETE）需 `Authorization: Bearer <token>`（`backend_security.token_ok`，hmac 时序安全比较）
- **CORS**：源白名单见 `backend_security.load_allowed_origins()`（tauri://localhost、127.0.0.1:1420、127.0.0.1:12333 等；可用 `GALTRANSL_ALLOWED_ORIGINS` 追加）
- **错误**：`{"error": "message"}`，HTTP 4xx/5xx
- **流式**：仅 `/api/projects/:id/name-table/ai-translate` 为流式 text/plain

### 全局端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 内嵌单页 Web UI |
| GET | `/api/version` | 版本号 |
| GET | `/api/version/check` | 版本 + 最新版本 + `update_available` |
| GET | `/api/translators` | 支持的翻译引擎列表；每项 `{name, description, label?, group?, order?}`（label/group/order 展示元数据单源，见 `TRANSLATOR_SUPPORTED`），隐藏清单唯一真源 `UtilityEngines.HIDDEN_TRANSLATORS` |
| GET | `/api/jobs` | 翻译任务历史 |
| GET | `/api/jobs/:job_id` | 单个任务详情（404 兜底） |
| POST | `/api/jobs` | 提交翻译任务 `{project_dir, config_file_name, translator, backend_profile?, backend_profile_data?, prompt_template_overrides?, file_filter?, config_overrides?}`（返回 202；file_filter 为文件子集，config_overrides 为点分键配置覆盖） |
| GET | `/api/plugins` | 插件元数据列表 |
| GET | `/api/problem-types` | 问题检测类型定义 |
| GET | `/api/translation-guidelines` | 翻译规范文件列表 |
| GET | `/api/app-settings` / PUT | 应用全局设置读写（含 MCP 门禁 `mcpHGateEnabled`/`mcpDisabledTools`）。**PUT 为整份覆写**：请求缺键或显式 null 一律回落默认值，调用方必须先 GET 再合并；写盘统一经 `AppSettings.save_app_settings` 留痕，其中「请求未携带却被改动」的键记 WARNING（缺键 PUT 会静默关掉 `writeApiCallLog`、清空 `mcpDisabledTools` 等） |
| GET | `/api/mcp-tools` | MCP 工具清单 `{tools: [{name, description, kind}]}`（设置页工具开关的唯一真源） |
| GET | `/api/project-config-template` | 默认项目配置 YAML 模板（带注释） |
| GET | `/api/prompt-templates` | 提示词模板列表 |
| GET | `/api/backend-profiles` | 全局API 配置列表 |
| GET/PUT/DELETE | `/api/backend-profiles/:name` | 全局API 配置读/写/删除 |
| POST | `/api/openai-models` | 探测 OpenAI 兼容接口模型列表 `{endpoint, token?, proxy?, timeout?}` |
| GET | `/api/dictionaries/common` | 公共字典目录与内容 |
| POST | `/api/dictionaries/common/create` / `save` / `delete` | 公共字典管理 |
| POST | `/api/dictionaries/parse` | 字典文本解析为结构化行 |
| POST | `/api/log` | 前端日志上报（写 frontend.log） |
| GET | `/api/projects/workspace-root` | 服务端 workspace 根目录 |
| POST | `/api/projects/init` | 服务端 workspace 根下创建项目 `{name, overwrite?}` |

### 项目级端点（`/api/projects/:id/...`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/config?config=xxx.yaml` | 读取项目配置（query 指定真实配置文件名，默认 config.yaml） |
| PUT | `/config` | 保存项目配置（会丢失注释） |
| GET | `/config-name` | 探测真实配置文件名（config.inc.yaml 优先） |
| GET | `/config-schema` | 参数路径→注释描述映射（设置界面参数解释） |
| POST | `/import` | 导入源文件 `{source_paths: []}` |
| GET | `/files` | 项目文件树（input/output/cache） |
| POST | `/reveal` | 系统文件管理器中定位文件/打开文件夹 |
| GET | `/cache` | 缓存文件列表 |
| GET | `/cache/:filename` | 读取单个缓存文件（`entries: CacheEntry[]`） |
| POST | `/cache/save` | 全量覆盖保存缓存条目 |
| POST | `/cache/delete-entry` | 按 index 删除单条 |
| POST | `/cache/delete-file` | 批量删除缓存文件 |
| POST | `/cache/search` | 跨缓存全文搜索 `{query, field, max_results, options?}`（`options.re` 为正则搜索，仅作用于搜索，替换仍为字面量） |
| POST | `/cache/replace` | 查找替换 `{query, replacement, field, dry_run}`；`src`/`problem` 字段拒绝替换（返回 400），`all` 仅译文侧字段 |
| POST | `/cache/replace-entry` | 单条缓存条目内替换（字段口径同 `/cache/replace`） |
| POST | `/cache/check` | 对条目重跑问题检测（`persist=true` 时写回缓存） |
| POST | `/cache/recheck-all` | 对项目全部翻译缓存文件重跑问题检测并写回 `problem`/`post_dst_preview`（后台异步，立即返回 202；文件范围与 `/problems`、构建输出一致，跳过 pass1/pass2 元数据与示例文件） |
| GET | `/cache/:filename/h-ranges` | 单文件 H 行区间（H 标记高亮） |
| GET | `/progress` | 翻译进度统计（total/translated/problems/failed/按文件，文件范围同上） |
| GET | `/runtime` | 实时运行时快照（**建议 2~3s 轮询**） |
| POST | `/runtime/notices/clear` | 清除未读提示 |
| POST | `/stop` | 停止当前翻译任务 |
| POST | `/check-model` | 校验模型可用性 `{translator, config_file_name, backend_profile?}`；返回含 `stages[]`（common.stageBackends 各阶段独立检测结果，主检测不适用/无 token 的提前返回分支也会附带） |
| POST | `/check-stage-models` | 独立检测 common.stageBackends 各阶段引用的 API 配置可用性 `{config_file_name?}`（设置页入口，无需选引擎；返回 `{ok, stages, message}`，同一 profile 只探活一次） |
| POST | `/check-batch-size` | 批次划分预检，计算最大可自然划分行数并返回超限文件 |
| POST | `/build/validate` | 构建前校验（仅提示不阻断） |
| POST | `/build-output` / `/build-output/:filename` | 从缓存构建输出文件（全量或指定文件） |
| GET | `/dictionary?config=` | 项目译前/GPT/译后字典内容 |
| GET | `/dictionary/project?config=` | 项目级字典管理视图 |
| POST | `/dictionary/project/create` / `save` / `delete` | 项目字典文件管理 |
| GET | `/problems?file=` | 翻译问题列表（不传 `file` 时覆盖全部翻译缓存文件） |
| GET | `/logs?source=&tail=` | 项目日志（engine/frontend，默认 2000 行） |
| GET | `/name-table` | 人名替换表（name替换表.csv/.xlsx） |
| POST | `/name-table/generate` | AI 自动生成人名表 |
| POST | `/name-table/save` | 保存人名表 |
| GET | `/name-dict` | 人名 SRC→DST 映射 |
| POST | `/name-table/ai-translate` | AI 批量翻译人名（流式） |
| GET | `/metadata/filemeta/:filename` | 文件级元数据（pass1_cache） |
| GET | `/metadata/batchmeta/:filename` | 批次级元数据（pass2_cache） |
| GET | `/metadata/globalprompt` | 全局分析（pass0_cache） |
| GET | `/metadata/plotroute` | 剧情路线图（pass0_cache） |
| GET | `/metadata/routeanalysis/:filename` | 路线分析分片（pass0_cache/route_analysis，文件名为安全化路线名） |
| POST | `/metadata/:type/:filename` | 保存单文件元数据条目 |
| POST | `/alt-translations` | 校验与合并备选译文（后处理阶段生成） |
| GET | `/fix-report` | 本次任务修复/改进报告（按文件分组：句号/说话人/原文/旧译文→新译文/问题类型/后端/写入位置）。采集自修复轮采纳点（`BaseSparseFixRound._parse_fix_response`），任务收尾时经 `finish_project_fix_report` 持久化到 `transl_cache/fix_report/latest.json`；运行态 Registry 优先，后端重启后回退读文件，均无返回 `exists: false`。每条明细带 `cache_path`（流水线名 → 缓存相对路径，如 `pass3_cache/x.txt.json`，前端据此跳转校对页；旧报告由 `backfill_fix_report_cache_paths` 按磁盘补齐） |
| POST | `/review/ai-suggest` | 校对页单句 AI 精修 `{file, index, draft?, prev_dst?, next_dst?, instruction?}`（`draft` 键存在即按原值使用，空串=按未翻译交给 AI；前后句缺省回退磁盘缓存），一次性不落盘，响应 `{suggestion, model, source}`。后端解析链：请求体指定 → `common.stageBackends.proofread`（「人工校对时 AI 精修」专用槽位，引用失效返回 400，不静默回退）→ 项目主配置 → 首个全局兼容配置；全局单飞，翻译任务运行中返回 409 |
| POST | `/metadata/search` | 文件/批次元数据文本检索 `{query, scope?, max_results?, re?}` |

## 并发模型

- 项目级并行：`workersPerProject`（并发翻译的文件/块数量，信号量控制）
- 文件内并行：`splitFile`（Num：每块 N 句；Equal：等分为 N 块；`splitFileCrossNum` 跨块重叠保上下文）
- 令牌池负载均衡：`tokenStrategy`（random 随机轮询；fallback 主备用切换）
- 自适应并发：`autoAdjustWorkers: true` 按 429 比例与延迟动态调并发（信号量预占/释放实现，见 `set_effective_workers`）
- 全局 RPM 限制：`globalRequestRPM`（进程级 `_GLOBAL_RPM_LOCK` 槽位）
- 整请求墙钟超时：`apiWallTimeout`（默认 900s，0 不限制）覆盖「等待响应 + 流式消费」；流式下 `apiTimeout` 只约束分片间隔，长流可无限拖，故必须另有墙钟兜底。超时抛 `APIWallTimeoutError`（继承 `TimeoutError`），不触发客户端重建，也不计入熔断（衡量的是「太慢」而非「不可用」）。检查点为 0.5s 轮询/分片边界，属粗粒度兜底而非精确 SLA
- 熔断：`apiBreakerThreshold`（默认 0 关闭，显式配置后生效）+ `apiBreakerCooldownSec`（默认 30s，按 1/2/4/8 倍阶梯，0 等价关闭）。按 endpoint 进程级共享，只统计服务端级错误（5xx / 连接中断 / `apiTimeout` 读超时），429 与业务错误不计；任意一次成功清零，冷却期内的旧账不再推高阶梯
- 重试预算：`maxApiRetries`（默认 6 次尝试上限；429 退避不计入预算）
- 客户端治理：HTTP 连接池有界 + 30s 空闲过期；客户端连续失败自动回收重建（旧客户端退役不立即关闭，退役引用仅在 `shutdown()` 统一释放）
- TTFT 上报：流式首字延迟状态上报至 `RuntimeState.ttft_states`（前端状态灯）
- 停止取消：`threading.Event` stop_event，worker 循环/请求轮询/退避睡眠均检查，可中断流式响应
- 测试隔离：`CSplitter` 用 `threading.local()` 隔离并发任务的块追踪状态

## 字典系统

- **GPT 字典**（竖线 `|` 分隔 `日文|中文|解释`；旧 Tab/四空格/`->` 格式仅作兼容读取）：注入提示词指导名称/术语/角色翻译
- **译前字典**：翻译前日文→日文替换（规范化变体、纠正口齿不清）
- **译后字典**：翻译后中文→中文替换，支持条件规则（`pre_src/post_src|判断词|查找词|替换词`，旧键名 `pre_jp/post_jp`/`pre_zh/post_zh` 仍兼容；判断词支持 `re:` 正则，`!re:` 取反可组合，`>`/`<` 限定与正则组合时告警回退字面量）
- 注释：仅整行行首 `//` 生效（`#` 与反斜杠不再作为注释符）
- 正则词条：搜索词加 `re:` 前缀（在 `1^`/`^^` 剥离之后判定，可组合，如 `1^re:A+`），全部字典类型（GPT/译前/译后/条件/场景/h 词库/禁用词库）支持，但 `1^`/`^^` 组合仅替换/GPT 类词条（译前/译后/条件/场景/GPT）识别，h 词库与禁用词库仅识别行首 `re:`；`1^`/`^^` 为上游遗留兼容语法（加载时告警建议迁移），等价正则写法：`1^词|替换` → `re:(?s)^(.*?)词|\1替换`（`(?s)` 跨行、替换列落盘 `\\1`）、`^^词|替换` → `re:^词|替换`；`\|` 表示字段内字面竖线（正则选择符写法 `re:あ\|い`）；非法正则一律回退字面量匹配（替换/GPT 词条与检测词表均是）；可匹配空串（零宽）的正则在替换/GPT 词条中丢弃，检测词表（h 词库/禁用词库）中同样回退字面量；`check_dic_use` 重叠词消费式去重由 `dictionary.skipOverlapCheck`（默认 true）控制
- 全局字典在 `Dict/` 目录，项目字典在项目根目录
- `GenDic` 引擎可自动生成「项目GPT字典-生成.txt」，支持 terms（本地提取词表逐词翻译）/ segments（分词+集合覆盖采样）双模式

## 插件系统

使用 bundle 的 [yapsy](https://github.com/tibonihoo/yapsy) 插件框架。插件位于 `plugins/`（全局）或 `<project>/plugins/`（项目局部），每个插件有 `.yaml` 清单文件：

- **GFilePlugin**：自定义文件格式 I/O（`load_file`/`save_file`），如 srt/lrc/vtt/epub
- **GTextPlugin**：文本处理流水线钩子（`before_src_processed`/`after_src_processed`/`before_dst_processed`/`after_dst_processed`）

## 开发环境配置和运行指南（后端）

### 环境要求

- **Python 3.12+**（依赖版本面向 3.12；`build_release_py312.py` 启动时显式校验）
- 操作系统：主要面向 Windows（构建脚本/批处理），核心逻辑跨平台

### 常用命令

```bash
# 安装依赖
pip install -r requirements.txt

# CLI 翻译
python -m GalTransl -p <项目目录> -t <翻译引擎> [-l debug|info|warning|error] [-lang zh-cn|en]

# 服务端（桌面端用，默认端口 12333）
python run_backend.py                # 默认 127.0.0.1:12333
python run_backend.py --port 18910   # 指定端口

# 终端批处理（Windows）
run_GalTransl_terminal.bat
```

### 测试（后端）

- 框架 `unittest`（异步用 `IsolatedAsyncioTestCase`，pytest 作为 runner）：`python -m pytest tests/ -v`
- 全量 runner：`python run_pytest_utf8.py`（以完整 Unicode 路径全量运行 `tests/`，规避中文路径下 PowerShell 的转码乱码；可透传 pytest 参数，如 `python run_pytest_utf8.py -v tests/test_xxx.py -k foo`）
- 测试文件在 `tests/test_*.py`，覆盖缓存/字典/元数据/API 端点/安全/运行时进度/剧情路线图/备选译文/语义复核/统一问题修复/GenDic terms 模式等
- 测试隔离：`tests/` 下的端到端测试（如 `test_forglobalprompt_standalone.py`、`test_forfilemeta.py`）均在 `tempfile.mkdtemp()` 中动态构造临时项目，不依赖任何机器上的真实项目路径

### 调试辅助（结合测试翻译项目）

- **测试翻译项目**：`sampleProject/` 是仓库自带的样例项目（含 `gt_input`/`transl_cache`、`config.inc.yaml`、字典与 `name替换表` 模板）。实际调试翻译效果时，可在仓库外自行准备一个完整项目（含 `gt_input`、`config.yaml`、译前/译后字典与人名表），通过 `-p <项目目录>` 指定。
- 翻译项目目录内的日志：`GalTransl.log`（引擎日志）、`api_calls.log`（API 调用明细）、`frontend.log`（前端上报日志）、`error.log`（任务错误日志）
- 服务端模式下调试级别由项目 `loggingLevel`（config.yaml common 段）控制
- `GALTRANSL_ALLOWED_ORIGINS`：追加 Web 模式前端跨域源
- `GALTRANSL_API_TOKEN`：启用写端点 Bearer 鉴权
