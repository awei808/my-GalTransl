import asyncio
import httpx
import math
from datetime import timedelta
from opencc import OpenCC
from typing import Any, Dict, Optional, List, Tuple
from collections import deque
from threading import Lock
from contextvars import ContextVar
from GalTransl.COpenAI import COpenAITokenPool, COpenAIToken
from GalTransl.ConfigHelper import CProxyPool, build_httpx_proxy_kwargs
from GalTransl import LOGGER, LANG_SUPPORTED
from GalTransl.i18n import GT_LANG, get_text
from GalTransl.ConfigHelper import (
    CProjectConfig,
)
from GalTransl.Utils import load_guideline_file
from GalTransl.Backend.utils import coerce_bool, coerce_positive_int_strict
from GalTransl.TerminalOutput import should_print_translation_logs
from openai import (
    RateLimitError,
    AsyncOpenAI,
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
)
from openai import DefaultAioHttpClient
from openai._types import NOT_GIVEN
import json
import random
import time
from contextlib import suppress
from GalTransl.server_runtime import WORKER_ID_CTX, set_live_snippets, set_ttft_state
from GalTransl.ApiLogger import api_logger

try:
    from pyreqwest.compatibility.httpx import HttpxTransport
    from pyreqwest.client import ClientBuilder as PyreqwestClientBuilder
except Exception:
    HttpxTransport = None
    PyreqwestClientBuilder = None


def _default_http_limits() -> httpx.Limits:
    """有界连接池：30s 空闲过期自愈指向已重启网关的僵尸空闲连接。

    单客户端（单 token 单引擎实例）100 并发上限远高于实际 worker 数，属安全值。
    """
    return httpx.Limits(
        max_keepalive_connections=20, max_connections=100, keepalive_expiry=30.0
    )


# 注入块开关默认值（internals.promptBlocks）：全 True = 与 0.5.0 之前行为一致。
# 仅覆盖「可安全关闭」的内容块；[Input]/[SourceLang]/[TargetLang] 不参与开关。
PROMPT_BLOCK_DEFAULTS: Dict[str, bool] = {
    "translationGuideline": True,
    "glossary": True,
    "plotMetadata": True,
    "batchMetadata": True,
    "globalPrompt": True,
}


_GLOBAL_RPM_LOCK = Lock()
_GLOBAL_NEXT_ALLOWED_TS = 0.0


class _MinIntervalSlotState:
    """单个 (endpoint, token) 的最小请求间隔节流状态（进程级共享）。

    next_slot_ts 为下一个可用请求发起时刻（time.monotonic 口径），
    lock 仅保护时隙占位计算，睡眠在锁外进行。
    """

    __slots__ = ("lock", "next_slot_ts")

    def __init__(self) -> None:
        self.lock = Lock()
        self.next_slot_ts = 0.0


# (endpoint, token) -> 节流状态。同一后端账号跨引擎实例统一限速：
# 后处理阶段每文件新建引擎实例，实例级计时会让首请求绕过节流（进程级注册表修复）。
_MIN_INTERVAL_SLOTS: Dict[Tuple[str, str], _MinIntervalSlotState] = {}
_MIN_INTERVAL_SLOTS_LOCK = Lock()


def _get_min_interval_slot(domain: str, token: str) -> _MinIntervalSlotState:
    """取（必要时创建）指定 (endpoint, token) 的共享节流状态。"""
    key = (domain, token)
    with _MIN_INTERVAL_SLOTS_LOCK:
        state = _MIN_INTERVAL_SLOTS.get(key)
        if state is None:
            state = _MinIntervalSlotState()
            _MIN_INTERVAL_SLOTS[key] = state
        return state


class APIWallTimeoutError(TimeoutError):
    """整请求墙钟超时（含流式消费）。

    与连接层超时区分：不得触发 API 客户端重建，否则慢后端会被反复新建连接池。
    """


class _CircuitBreakerState:
    """单个 endpoint 的熔断状态（进程级共享）。

    consecutive_failures 只累计「服务端不可用」类错误（5xx/连接中断/读超时），
    429 限流与墙钟超时（太慢≠不可用）不计入；任一成功即清零并重置 trip_count。
    """

    __slots__ = ("lock", "consecutive_failures", "open_until_ts", "trip_count", "notified_until")

    def __init__(self) -> None:
        self.lock = Lock()
        self.consecutive_failures = 0
        self.open_until_ts = 0.0
        self.trip_count = 0
        # 同一段冷却只提示一次，避免 40 个 worker 各打一条 WARNING
        self.notified_until = 0.0


# endpoint(domain) -> 熔断状态。按服务端聚合：同域多 key 共用一个熔断器。
_BREAKERS: Dict[str, _CircuitBreakerState] = {}
_BREAKERS_LOCK = Lock()

# (配置键, repr(原值)) -> 已提示过，避免多引擎实例重复刷同一条告警
_GUARD_WARNED: set[tuple] = set()
_GUARD_WARNED_LOCK = Lock()


def _get_breaker(domain: str) -> _CircuitBreakerState:
    """取（必要时创建）指定 endpoint 的熔断状态。"""
    with _BREAKERS_LOCK:
        state = _BREAKERS.get(domain)
        if state is None:
            state = _CircuitBreakerState()
            _BREAKERS[domain] = state
        return state


class _RateLimitBreakerState:
    """单个 endpoint 的持续限流（429）熔断状态（进程级共享）。

    429 不消耗尝试预算、不计入错误率配额、也不触发服务端熔断，持续限流
    原本没有任何终止路径（任务会以退避节奏无限空转且完全静默）。本状态
    只累计「纯 429 连击」：任一成功或非 429 结果都打断连击（其他失败由
    服务端熔断/错误率配额接管）；冷却期内旧在途请求的 429 不递增，避免
    冷却被自己的余波续期。last_trip_ts 用于跨任务残留防护：距上次触发超
    过清零窗口（见 _rate_limit_trip_reset_sec）时 trip_count 归零重新宽限。
    last_warn_ts 用于 60s 节流告警。
    """

    __slots__ = (
        "lock",
        "consecutive_429",
        "open_until_ts",
        "trip_count",
        "last_trip_ts",
        "notified_until",
        "last_warn_ts",
    )

    def __init__(self) -> None:
        self.lock = Lock()
        self.consecutive_429 = 0
        self.open_until_ts = 0.0
        self.trip_count = 0
        self.last_trip_ts = 0.0
        # 同一段冷却只提示一次，避免多 worker 各打一条 WARNING
        self.notified_until = 0.0
        # 429 节流告警：同域 60s 最多一条 WARNING
        self.last_warn_ts = 0.0


# endpoint(domain) -> 持续限流熔断状态。按服务端聚合：同域多 key 共用一个。
_RATE_LIMIT_BREAKERS: Dict[str, _RateLimitBreakerState] = {}
_RATE_LIMIT_BREAKERS_LOCK = Lock()

# 距上次触发超过该时长则重置触发轮次：进程级状态会跨任务残留（服务端模式同进程
# 先后跑多个任务），避免新任务失去宽限轮次而「首次触发即被终止」。
# 下限 6h：必须显著大于默认配置下相邻两次触发的自然间隔（满阶梯冷却 8×base +
# 重新凑满阈值的退避时间，阈值×单次退避上限 257s），否则阶梯升级与终止机制失效。
_RATE_LIMIT_TRIP_RESET_SEC = 21600.0


def _get_rate_limit_breaker(domain: str) -> _RateLimitBreakerState:
    """取（必要时创建）指定 endpoint 的持续限流熔断状态。"""
    with _RATE_LIMIT_BREAKERS_LOCK:
        state = _RATE_LIMIT_BREAKERS.get(domain)
        if state is None:
            state = _RateLimitBreakerState()
            _RATE_LIMIT_BREAKERS[domain] = state
        return state


def _infer_provider(model_name: str) -> str:
    """按模型名自动推断服务商，用于 thinking 参数路由。"""
    n = (model_name or "").lower()
    if "qwen" in n:
        return "qwen"
    if "glm" in n:
        return "zhipu"
    if "gemini" in n:
        return "gemini"
    if "claude" in n:
        return "anthropic"
    if "grok" in n:
        return "grok"
    if "kimi" in n or "moonshot" in n:
        return "kimi"
    if "reasoner" in n or "deepseek" in n:
        return "deepseek"
    return "openai"

# 最近一次 LLM 请求的模型/流式标志：用 ContextVar 按 asyncio task 隔离，
# 避免多 worker 并发调用 ask_chatbot 时实例属性互相覆盖
_LAST_CHATBOT_MODEL_CTX: ContextVar = ContextVar("galtransl_last_chatbot_model", default="")
_LAST_CHATBOT_STREAM_CTX: ContextVar = ContextVar("galtransl_last_chatbot_stream", default=False)


class RequestHealthMetrics:
    def __init__(self) -> None:
        self._samples: deque[tuple[float, float, bool]] = deque()
        # 流式首字响应时间样本（秒），仅成功且流式请求记录
        self._ttft_samples: deque[tuple[float, float]] = deque()
        self._lock = Lock()

    def _trim_locked(self, now: float, window_seconds: float) -> None:
        cutoff = now - max(5.0, float(window_seconds))
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        while self._ttft_samples and self._ttft_samples[0][0] < cutoff:
            self._ttft_samples.popleft()

    def record(self, latency_seconds: float, is_rate_limited: bool, ttft_seconds: float | None = None) -> None:
        now = time.monotonic()
        latency = max(0.0, float(latency_seconds))
        with self._lock:
            self._samples.append((now, latency, bool(is_rate_limited)))
            if ttft_seconds is not None:
                self._ttft_samples.append((now, max(0.0, float(ttft_seconds))))
            self._trim_locked(now, 120.0)

    def snapshot(self, window_seconds: float = 30.0) -> dict:
        now = time.monotonic()
        with self._lock:
            self._trim_locked(now, window_seconds)
            total = len(self._samples)
            if total == 0:
                return {
                    "total": 0,
                    "rate_limited": 0,
                    "rate_limited_ratio": 0.0,
                    "avg_latency": 0.0,
                    "avg_ttft": 0.0,
                    "p95_ttft": 0.0,
                }
            rate_limited = sum(1 for _, _, limited in self._samples if limited)
            avg_latency = sum(lat for _, lat, _ in self._samples) / total
            if self._ttft_samples:
                ttf = sorted(f for _, f in self._ttft_samples)
                avg_ttft = sum(ttf) / len(ttf)
                idx = min(len(ttf) - 1, int(math.ceil(0.95 * len(ttf))) - 1)
                p95_ttft = ttf[max(0, idx)]
            else:
                avg_ttft = 0.0
                p95_ttft = 0.0
            return {
                "total": total,
                "rate_limited": rate_limited,
                "rate_limited_ratio": rate_limited / total,
                "avg_latency": avg_latency,
                "avg_ttft": avg_ttft,
                "p95_ttft": p95_ttft,
            }


class EmptyTokenPool:
    """空令牌池占位：主 profile 不可用时保证 init_chatbot 不崩溃（不发任何请求）。

    检测/复核轮与统一修复轮共用：未传 token_pool 且主 profile 构建失败时降级用它，
    使「无可用端点」表现为跳过而非抛错。
    """

    def get_available_token(self) -> list:
        return []


# 引擎名 -> 后端模块路径。init_gptapi 依赖它惰性加载（importlib）目标模块：
# 模块加载时 @register_engine 装饰器运行，把「name -> 构造工厂」写入 ENGINE_REGISTRY。
ENGINE_MODULE_PATHS: dict[str, str] = {
    "ForGlobalPrompt": "GalTransl.Backend.ForGlobalPrompt",
    "ForRouteAnalysis": "GalTransl.Backend.ForRouteAnalysis",
    "ForGlobalAnalysis": "GalTransl.Backend.ForGlobalAnalysis",
    "ForGal-json-translate": "GalTransl.Backend.ForGalJsonTranslate",
    # 旧引擎名别名：兼容旧配置/旧任务，指向同一模块
    "ForGal-json-multi-chat": "GalTransl.Backend.ForGalJsonTranslate",
    "ForImproveTranslation": "GalTransl.Backend.ForImproveTranslation",
    "ForBRStation": "GalTransl.Backend.ForBRStation",
    "ForJPResidue": "GalTransl.Backend.ForJPResidue",
    "ForBanWordFix": "GalTransl.Backend.ForBanWordFix",
    "ForFixRound": "GalTransl.Backend.ForFixRound",
    "ForSemCheck": "GalTransl.Backend.ForSemCheck",
    "ForSemCheckAgain": "GalTransl.Backend.ForSemCheckAgain",
    "ForToneCheck": "GalTransl.Backend.ForToneCheck",
    "ForToneCheckAgain": "GalTransl.Backend.ForToneCheckAgain",
    "ForVerboseCheck": "GalTransl.Backend.ForVerboseCheck",
    "ForVerboseCheckAgain": "GalTransl.Backend.ForVerboseCheckAgain",
    "ForFluencyCheck": "GalTransl.Backend.ForFluencyCheck",
    "ForFluencyCheckAgain": "GalTransl.Backend.ForFluencyCheckAgain",
    "GenDic": "GalTransl.Backend.GenDic",
    "ForFileMetaData": "GalTransl.Backend.ForFileMetaData",
    "ForBatchMetaData": "GalTransl.Backend.ForBatchMetaData",
    "ForPlotRouteMap": "GalTransl.Backend.ForPlotRouteMap",
    "rebuildr": "GalTransl.Backend.RebuildTranslate",
    "rebuilda": "GalTransl.Backend.RebuildTranslate",
}

# 引擎注册表：eng_type 名称 -> 惰性构造工厂。
# 各后端子类用 @register_engine("名称") 装饰器登记；init_gptapi 从本表取工厂调用。
ENGINE_REGISTRY: dict[str, callable] = {}


def register_engine(name: str):
    """类装饰器：把后端类登记到引擎注册表（ENGINE_REGISTRY）。

    登记的值为惰性构造工厂：构造时才 import 所在模块并实例化类。
    name 必须已声明于 ENGINE_MODULE_PATHS，且类所在模块与之匹配，否则报错提示。

    Args:
        name: 引擎类型标识（eng_type），如 "ForGal-json-translate"。
    """
    def _deco(cls):
        _module = cls.__module__
        _cls_name = cls.__name__
        declared_module = ENGINE_MODULE_PATHS.get(name)
        if declared_module is None:
            raise ValueError(
                f"@register_engine({name!r}) 未在 ENGINE_MODULE_PATHS 中声明，"
                f"init_gptapi 将无法惰性加载该引擎，请在 BaseEngine.py 中补全映射"
            )
        if declared_module != _module:
            raise ValueError(
                f"@register_engine({name!r}) 模块不匹配：声明 {declared_module}，"
                f"实际 {_module}"
            )

        def _factory(config, eng_type, proxy_pool, token_pool):
            import importlib
            module = importlib.import_module(_module)
            impl = getattr(module, _cls_name)
            return impl(config, eng_type, proxy_pool, token_pool)

        ENGINE_REGISTRY[name] = _factory
        return cls
    return _deco


def _apply_change_prompt(config: CProjectConfig, prompt: str) -> str:
    """应用 common.gpt.change_prompt 对 user 提示词模板的修改。

    AdditionalPrompt：在模板头部拼接 "# Additional Requirements: <内容>"；
    OverwritePrompt：用 prompt_content 整体替换模板。两者仅当 prompt_content
    非空时生效（change_prompt 默认 "no" 直接返回原模板）。

    翻译轮在 init_chatbot 中调用本函数；修复轮在覆盖专用模板后经
    BaseFixRound._finalize_prompts 再次调用，使同一配置对修复轮同样生效。
    """
    common = CProjectConfig.getProjectConfig(config)["common"]
    change_prompt = common.get("gpt.change_prompt", "no")
    prompt_content = common.get("gpt.prompt_content", "")
    if change_prompt == "AdditionalPrompt" and prompt_content != "":
        prompt = "# Additional Requirements: " + prompt_content + "\n" + prompt
    if change_prompt == "OverwritePrompt" and prompt_content != "":
        prompt = prompt_content
    return prompt


class BaseEngine:
    """LLM API 客户端基类：所有翻译/元数据/字典后端共用的底层能力。

    负责 OpenAI 兼容客户端的构建（token 池/代理池/思考参数）、统一的重试退避、
    429 限速处理、全局 RPM 限制、API 调用日志、请求健康度统计，以及提示词占位符
    装配（_build_prompt_request）。不含任何翻译流水线逻辑。
    """

    def __init__(
        self,
        config: CProjectConfig,
        eng_type: str,
        proxy_pool: Optional[CProxyPool] = None,
        token_pool: COpenAITokenPool = None,
    ) -> None:
        """
        Args:
            config: 项目配置对象。
            eng_type: 引擎类型标识。
            proxy_pool: 代理池对象，为 None 时不使用代理。
            token_pool: API Token 池，管理多个 API 密钥的轮换。
        """
        self.pj_config: CProjectConfig = config
        self.eng_type: str = eng_type
        self.last_file_name: str = ""
        # 翻译规范
        if val := config.getKey("gpt.translation_guideline"):
            guideline_file = val
        else:
            guideline_file = "Basic.md"
        self.pj_config.translation_guideline = load_guideline_file(guideline_file)

        # 保存间隔
        if val := config.getKey("save_steps"):
            self.save_steps = val
        else:
            self.save_steps = 1
        # 语言设置
        if val := config.getKey("language"):
            sp = val.split("2")
            self.source_lang = sp[0]
            self.target_lang = sp[-1]
        elif val := config.getKey("sourceLanguage"):  # 兼容旧版本配置
            self.source_lang = val
            self.target_lang = config.getKey("targetLanguage")
        else:
            self.source_lang = "ja"
            self.target_lang = "zh-cn"
        if self.source_lang not in LANG_SUPPORTED.keys():
            raise ValueError(
                get_text("invalid_source_language", GT_LANG, self.source_lang)
            )
        else:
            self.source_lang = LANG_SUPPORTED[self.source_lang]
        if self.target_lang not in LANG_SUPPORTED.keys():
            raise ValueError(
                get_text("invalid_target_language", GT_LANG, self.target_lang)
            )
        else:
            self.target_lang = LANG_SUPPORTED[self.target_lang]

        # 跳过h
        self.skipH = config.getKey("skipH", False)

        self.tokenProvider = token_pool

        metrics = getattr(config, "request_health_metrics", None)
        if metrics is None:
            metrics = RequestHealthMetrics()
            setattr(config, "request_health_metrics", metrics)
        self.request_health_metrics: RequestHealthMetrics = metrics

        backend_rpm = 0
        try:
            backend_rpm = int(
                config.getBackendConfigSection("OpenAI-Compatible").get(
                    "globalRequestRPM", 0
                )
                or 0
            )
        except Exception:
            backend_rpm = 0
        self.global_request_rpm = max(0, backend_rpm)

        if config.getKey("internals.enableProxy") == True:
            self.proxyProvider = proxy_pool
        else:
            self.proxyProvider = None

        self._shutdown_done = False
        # 客户端韧性：连续传输错误的客户端自动重建。失败计数以客户端对象本身为键
        # （对象被 _retired_clients 持引用，无 id 复用问题）。
        self._client_failure_counts: dict[AsyncOpenAI, int] = {}
        self._retired_clients: list[AsyncOpenAI] = []
        self._client_recycle_lock = asyncio.Lock()

        if self.target_lang == "Simplified_Chinese":
            self.opencc = OpenCC("t2s.json")
        elif self.target_lang == "Traditional_Chinese":
            self.opencc = OpenCC("s2tw.json")

    @staticmethod
    def _coerce_bool(value) -> bool:
        return coerce_bool(value, default=False)

    @staticmethod
    def _coerce_positive_int(value: Any, default: int) -> int:
        try:
            result = int(value)
        except (TypeError, ValueError):
            result = default
        return max(1, result)

    @staticmethod
    def _coerce_optional_int(value: Any, default: int) -> int:
        # 请求次数上限：0 或负数表示不限制；非法值回退默认。
        try:
            result = int(value)
        except (TypeError, ValueError):
            return default
        return max(0, result)

    @staticmethod
    def _coerce_ratio(value: Any, default: float) -> float:
        # 错误率上限：[0.0, 1.0]，<=0 表示不限制；非法值回退默认。
        try:
            result = float(value)
        except (TypeError, ValueError):
            return default
        if result <= 0 or result > 1:
            return 0.0
        return result

    @staticmethod
    def _coerce_nonneg_float(value: Any, default: float) -> float:
        # 最小请求间隔(秒)：>=0，0 表示不限制；非法值回退默认。
        try:
            result = float(value)
        except (TypeError, ValueError):
            return default
        return max(0.0, result)

    @staticmethod
    def _coerce_bounded(value: Any, default: float, low: float, high: float) -> float:
        """落 [low, high] 区间的数值；非数字/越界/NaN 回退 default。

        安全类配置（在途上限、墙钟）越界必须回退安全默认，而不是夹成 0——
        0 在这几个键上表示「不限制」，负值笔误会静默关掉防护。
        """
        if isinstance(value, bool):
            return default
        try:
            result = float(value)
        except (TypeError, ValueError):
            return default
        if result != result or result < low or result > high:
            return default
        return result

    @classmethod
    def _coerce_bounded_int(
        cls, value: Any, default: float, low: float, high: float
    ) -> int:
        """整型安全配置：0 保留为「不限制」，非零小数至少取 1，越界回退默认。

        直接用 int() 会把 0.5 截成 0——在这些键上 0 是「关闭防护」，
        等于用笔误静默关掉在途闸/熔断；故非零值向上兜到 1。
        """
        result = cls._coerce_bounded(value, default, low, high)
        if result <= 0:
            return 0
        return max(1, int(round(result)))

    def _warn_if_guard_clamped(self, backend_cfg: dict) -> None:
        """并发防护键与生效值不一致时提示实际值（进程级每键只提示一次）。

        后处理阶段每文件新建引擎实例，不去重会让同一笔配置打印 N 条。
        """
        entries = (
            ("apiWallTimeout", backend_cfg.get("apiWallTimeout", 900), self.api_wall_timeout),
            ("apiBreakerThreshold", backend_cfg.get("apiBreakerThreshold", 0), self.api_breaker_threshold),
            ("apiBreakerCooldownSec", backend_cfg.get("apiBreakerCooldownSec", 30), self.api_breaker_cooldown_sec),
            ("apiRateLimitBreakerThreshold", backend_cfg.get("apiRateLimitBreakerThreshold", 20), self.api_rate_limit_breaker_threshold),
            ("apiRateLimitBreakerCooldownSec", backend_cfg.get("apiRateLimitBreakerCooldownSec", 120), self.api_rate_limit_breaker_cooldown_sec),
            ("apiRateLimitBreakerMaxTrips", backend_cfg.get("apiRateLimitBreakerMaxTrips", 3), self.api_rate_limit_breaker_max_trips),
        )
        for key, raw, effective in entries:
            try:
                if float(raw) == float(effective):
                    continue
            except (TypeError, ValueError):
                pass
            token_key = (key, repr(raw))
            with _GUARD_WARNED_LOCK:
                if token_key in _GUARD_WARNED:
                    continue
                _GUARD_WARNED.add(token_key)
            LOGGER.warning(f"[api] 配置 {key}={raw!r} 已按 {effective:g} 生效")

    @staticmethod
    def _coerce_error_wait(value: Any) -> float:
        # API 错误重试等待(秒)："auto"/空/非法 -> -1（指数退避），数字 -> float（固定退避，支持亚秒）。
        # bool 是 int 的子类，显式拒绝，避免 True/False 被当作 1/0 秒。
        if isinstance(value, bool):
            return -1.0
        if isinstance(value, (int, float)):
            result = float(value)
        else:
            raw_wait = str(value).strip().lower()
            if raw_wait == "auto" or raw_wait == "":
                return -1.0
            try:
                result = float(raw_wait)
            except (TypeError, ValueError):
                return -1.0
        # nan/inf 无意义，统一回退指数退避；负数视为 auto（与文档范围 0-120 对齐）
        if not math.isfinite(result) or result < 0:
            return -1.0
        return result

    def _apply_internal_prompt_template_overrides(self) -> None:
        """Apply runtime prompt-template overrides passed from backend service layer."""
        system_prompt_override = self.pj_config.getKey(
            "internals.prompt_template.system_prompt_override", None
        )
        user_prompt_override = self.pj_config.getKey(
            "internals.prompt_template.user_prompt_override", None
        )
        if isinstance(system_prompt_override, str):
            self.system_prompt = system_prompt_override
        if isinstance(user_prompt_override, str):
            self.trans_prompt = user_prompt_override

    def _setup_prompts(self, eng_type: str, config: CProjectConfig) -> None:
        """在 system_prompt / trans_prompt 赋值之后统一应用 override 并初始化 LLM 客户端。

        子类 __init__ 依次执行 super().__init__()、赋值 system_prompt/trans_prompt 后，
        调用本方法完成「应用用户模板 override → 初始化聊天客户端」两步。调用顺序即
        标准顺序：override 先于 init_chatbot，因此 init_chatbot 内部的 change_prompt
        逻辑会覆盖 override 结果（向后兼容）。

        注意：GenDic 刻意保持「先 init_chatbot 后 override」的原始顺序，不使用本方法。
        """
        self._apply_internal_prompt_template_overrides()
        self.init_chatbot(eng_type, config)

    def _effective_backend_section(
        self, section_name: str = "OpenAI-Compatible", config: Optional[CProjectConfig] = None
    ) -> dict:
        """解析本引擎生效的 API 配置段。

        大阶段独立 API：token 池携带其来源 profile 的配置段（backend_section）时，
        实例级配置优先于项目全局 backendSpecific；未携带时行为与旧版一致。
        任务级参数（如 globalRequestRPM）仍读主配置，不经此方法覆盖。

        config 缺省时回退 self.pj_config（真实引擎均已由 __init__ 赋值）。
        """
        if section_name == "OpenAI-Compatible":
            token_provider = getattr(self, "tokenProvider", None)
            pool_section = getattr(token_provider, "backend_section", None)
            if isinstance(pool_section, dict):
                return pool_section
        cfg = config if config is not None else getattr(self, "pj_config", None)
        if cfg is None:
            raise AttributeError("无可用配置源（config 参数与 self.pj_config 均缺失）")
        return cfg.getBackendConfigSection(section_name)

    def init_chatbot(self, eng_type: str, config: CProjectConfig) -> None:
        # 废弃的 SakuraLLM 代码：eng_type 无 sakura 名称，SakuraLLM 分支实际不可达（Sakura 配置段已移除）。
        # 各后端在 config.inc.yaml 的 backendSpecific 下独立配置，互不影响。
        section_name = "SakuraLLM" if "sakura" in (eng_type or "").lower() else "OpenAI-Compatible"
        backend_cfg = self._effective_backend_section(section_name, config)

        # API 调用限制（后端级、可独立配置）：错误率上限 / 最小请求间隔 / 请求次数上限。
        # 缺键或值为 0 均表示「不限制」；非法值回退为 0。
        # DefaultProjectConfig 出厂模板（新建项目与旧项目深合并共用）自带
        # apiMinIntervalSec=0.5，即默认节流 0.5 秒；但全局 API 配置（profile）会整段覆盖
        # backendSpecific，那一路以 profile 为准。错误率上限与请求次数上限在出厂模板中不设置，
        # 需用户在 backendSpecific 段显式配置才启用，避免被悄悄开启终止条件。
        self.api_max_error_rate = self._coerce_ratio(backend_cfg.get("apiMaxErrorRate", 0), 0)
        self.api_min_interval_sec = self._coerce_nonneg_float(backend_cfg.get("apiMinIntervalSec", 0), 0)
        self.api_max_requests = self._coerce_optional_int(backend_cfg.get("apiMaxRequests", 0), 0)
        # 整请求墙钟超时：流式下 apiTimeout 只按 chunk 间隔生效，长流可无限延长
        self.api_wall_timeout = self._coerce_bounded(
            backend_cfg.get("apiWallTimeout", 900), 900, 0, 86400
        )
        # 熔断：连续服务端级失败后全局暂停，避免各 worker 各自重试持续打崩上游。
        # 缺省 0（关闭）：会主动暂停全部请求，属强干预，需用户显式配置才启用
        self.api_breaker_threshold = self._coerce_bounded_int(
            backend_cfg.get("apiBreakerThreshold", 0), 0, 0, 1000
        )
        self.api_breaker_cooldown_sec = self._coerce_bounded(
            backend_cfg.get("apiBreakerCooldownSec", 30), 30, 0, 3600
        )
        # 持续限流熔断：连续 429（无成功穿插）达阈值后全局冷却，冷却数轮仍持续则终止任务。
        # 429 在现有机制下是「无终止路径」的：maxApiRetries 不计入、错误率配额排除、
        # 服务端熔断不认，上游持续 429 时任务会无限空转且完全静默。
        # 阈值默认 20（默认开启，20 次纯 429 已排除突发限流的误伤）；threshold=0 关闭，
        # maxTrips=0 表示只冷却不终止。cooldown=0 表示不冷却（闸门不生效），但仍按
        # maxTrips 计次终止；触发轮次距上次触发超 30 分钟自动清零（跨任务残留防护）。
        self.api_rate_limit_breaker_threshold = self._coerce_bounded_int(
            backend_cfg.get("apiRateLimitBreakerThreshold", 20), 20, 0, 10000
        )
        self.api_rate_limit_breaker_cooldown_sec = self._coerce_bounded(
            backend_cfg.get("apiRateLimitBreakerCooldownSec", 120), 120, 0, 3600
        )
        self.api_rate_limit_breaker_max_trips = self._coerce_bounded_int(
            backend_cfg.get("apiRateLimitBreakerMaxTrips", 3), 3, 0, 100
        )
        self._warn_if_guard_clamped(backend_cfg)
        self._request_count = 0
        # 实例级节流状态仅作无 (endpoint, token) 键时的兜底；常规路径用进程级共享状态
        self._min_interval_state: Optional[_MinIntervalSlotState] = None
        self._total_requests = 0
        self._failed_requests = 0
        self._rate_lock = Lock()

        self.api_timeout = backend_cfg.get(
            "apiTimeout", 300
        )
        self.apiErrorWait = backend_cfg.get("apiErrorWait", "auto")
        # 规范化 apiErrorWait："auto"/非法值->-1（指数退避），数字->float（固定退避，支持亚秒）
        self.apiErrorWait = self._coerce_error_wait(self.apiErrorWait)
        self.tokenStrategy = backend_cfg.get("tokenStrategy", "random")
        self.stream = backend_cfg.get("stream", True)
        # 单次 LLM 调用的最大尝试预算（不含 429 限流重试）：默认 6，
        # 死端点不再无限重试，耗尽后由上层失败兜底（跳批/留待下次运行）
        self.max_api_retries = coerce_positive_int_strict(
            backend_cfg.get("maxApiRetries", 6), 6
        )
        # 思考相关配置（profile 级，缺省时零发送，向后兼容）
        self.provider = backend_cfg.get("provider", "auto")
        self.thinking_mode = backend_cfg.get("thinking_mode", "default")
        self.reasoning_effort = backend_cfg.get("reasoning_effort", "")
        self.extra_body_raw = backend_cfg.get("extra_body", "")

        self.trans_prompt = _apply_change_prompt(config, self.trans_prompt)

        if self.proxyProvider:
            proxy_addr = self.proxyProvider.getProxy().addr
        else:
            proxy_addr = None

        self.client_list = []
        for token in self.tokenProvider.get_available_token():
            http_client = self._build_http_client(proxy_addr)

            client = AsyncOpenAI(
                api_key=token.token,
                base_url=token.domain,
                max_retries=0,
                http_client=http_client,
            )
            self.client_list.append((client, token))
            # 只记脱敏 token 与域名，避免完整密钥进入日志
            LOGGER.debug(f"[api] 创建客户端 domain={token.domain} token={token.maskToken()}")

        LOGGER.info(
            f"[api] 后端初始化 eng_type={eng_type} provider={self.provider} "
            f"stream={self.stream} thinking_mode={self.thinking_mode} "
            f"reasoning_effort={self.reasoning_effort or '未设置'} "
            f"可用key数={len(self.client_list)} "
            f"apiMinIntervalSec={self.api_min_interval_sec or '不限制'} "
            f"apiWallTimeout={self.api_wall_timeout or '不限制'} "
            f"熔断={self.api_breaker_threshold if self.api_breaker_threshold > 0 else '关闭'}"
            + (
                f"/{self.api_breaker_cooldown_sec:g}s"
                if self.api_breaker_threshold > 0
                else ""
            )
            + f" 限流熔断={self.api_rate_limit_breaker_threshold if self.api_rate_limit_breaker_threshold > 0 else '关闭'}"
            + (
                f"/{self.api_rate_limit_breaker_cooldown_sec:g}s×{self.api_rate_limit_breaker_max_trips or '∞'}"
                if self.api_rate_limit_breaker_threshold > 0
                else ""
            )
        )

    @staticmethod
    def _build_http_client(proxy_addr: Optional[str]):
        """构建单个 token 使用的 HTTP 客户端（无代理走 pyreqwest，有代理回退 httpx）。"""
        trust_env = False  # 不使用系统代理
        proxy_kwargs = build_httpx_proxy_kwargs(proxy_addr)
        if HttpxTransport is not None and not proxy_kwargs:
            try:
                pyreqwest_client = None
                if PyreqwestClientBuilder is not None:
                    pyreqwest_client = (
                        PyreqwestClientBuilder()
                        .pool_idle_timeout(timedelta(seconds=30))
                        .pool_max_idle_per_host(20)
                        .build()
                    )
                return httpx.AsyncClient(
                    trust_env=trust_env,
                    limits=_default_http_limits(),
                    transport=HttpxTransport(pyreqwest_client)
                    if pyreqwest_client is not None
                    else HttpxTransport(),
                )
            except Exception as e:
                LOGGER.warning(
                    f"初始化 pyreqwest HttpxTransport 失败，回退 DefaultAioHttpClient: {e}"
                )
        elif HttpxTransport is not None and proxy_kwargs:
            LOGGER.warning(
                "检测到代理配置，当前回退到 DefaultAioHttpClient（pyreqwest transport 路径未启用代理注入）"
            )
        return DefaultAioHttpClient(
            trust_env=trust_env,
            limits=_default_http_limits(),
            **proxy_kwargs,
        )

    @staticmethod
    def _is_transport_error(error: BaseException) -> bool:
        """判断是否为连接层错误（可安全通过重建客户端恢复）。

        5xx/429/认证等 API 状态错误不在此列，避免无意义的客户端重建；
        墙钟超时属于「后端慢」而非连接池损坏，重建无益，故也排除。
        """
        if isinstance(error, APIWallTimeoutError):
            return False
        return isinstance(
            error,
            (
                APIConnectionError,
                APITimeoutError,
                httpx.TransportError,
                TimeoutError,
                ConnectionError,
                OSError,
            ),
        )

    @staticmethod
    def _is_server_side_error(error: BaseException) -> bool:
        """是否属于「服务端不可用」类错误，用于熔断计数。

        429 限流是正常速率约束，不计；墙钟超时衡量的是「太慢」而非「不可用」，
        也排除——否则默认阈值(8)小于在途上限(12)时，一批慢请求同时到点就会
        把健康但慢的后端熔断掉。
        """
        if isinstance(error, RateLimitError):
            return False
        if isinstance(error, APIWallTimeoutError):
            return False
        if isinstance(error, (InternalServerError, APIConnectionError, APITimeoutError)):
            return True
        if isinstance(error, (httpx.TransportError, TimeoutError, ConnectionError, OSError)):
            return True
        status = getattr(error, "status_code", None)
        return isinstance(status, int) and status >= 500

    # 「输入超出模型上下文上限」的错误消息特征（小写包含匹配）
    _CONTEXT_LIMIT_MARKERS = (
        "input exceeds the context limit",  # 实测（400: Input exceeds the context limit）
        "context_length_exceeded",  # OpenAI 错误码
        "maximum context length",  # OpenAI/Azure 常见表述
        "context length exceeded",  # Anthropic/Gemini 等价表述
    )

    @staticmethod
    def _is_context_limit_error(error: BaseException) -> bool:
        """是否为「输入超出上下文上限」的确定性 400 错误（重试无法恢复）。

        口径保守：HTTP 状态必须为 400，且错误消息命中上下文超限特征；
        普通 400（参数/权限/内容策略等）不命中，维持原有重试路径。
        """
        status = getattr(error, "status_code", None)
        if not isinstance(status, int):
            status = getattr(getattr(error, "response", None), "status_code", None)
        if status != 400:
            return False
        text = str(error).lower()
        if not text:
            return False
        return any(marker in text for marker in BaseEngine._CONTEXT_LIMIT_MARKERS)

    async def _recycle_failed_client(
        self, failed_client: AsyncOpenAI, token: COpenAIToken
    ) -> Optional[AsyncOpenAI]:
        """连续传输错误后原地替换单个不健康的 API 客户端（全新连接池），不打断其他 worker。

        替换出的旧客户端移入 _retired_clients 持引用：既防其他 worker 仍在其上的
        在途请求被误关，也顺带保证其内存地址不被复用。关闭统一延迟到 shutdown()。
        """
        if getattr(self, "_shutdown_done", False):
            return None
        async with self._client_recycle_lock:
            # 锁内复查：shutdown 可能在外层检查后、加锁前完成置位并关闭全部
            # 客户端（其快照不含新建客户端），此时重建将泄漏到进程退出
            if getattr(self, "_shutdown_done", False):
                return None
            current = next(
                (
                    pair
                    for pair in self.client_list
                    if pair[0] is failed_client and pair[1] is token
                ),
                None,
            )
            if current is None:
                return None

            proxy_addr = None
            if self.proxyProvider:
                try:
                    proxy_addr = self.proxyProvider.getProxy().addr
                except Exception:
                    proxy_addr = None

            replacement = AsyncOpenAI(
                api_key=token.token,
                base_url=token.domain,
                max_retries=0,
                http_client=self._build_http_client(proxy_addr),
            )
            self.client_list = [
                (replacement if client is failed_client else client, pair_token)
                for client, pair_token in self.client_list
            ]
            self._retired_clients.append(failed_client)
            LOGGER.warning(f"连续网络错误，已刷新 API 客户端 [{token.maskToken()}]")
            return replacement

    @staticmethod
    def _is_stop_requested(pj_config: CProjectConfig) -> bool:
        stop_event = getattr(pj_config, "stop_event", None)
        return stop_event is not None and stop_event.is_set()

    def _check_stop_requested(self) -> None:
        if self._is_stop_requested(self.pj_config):
            from GalTransl.Service import JobCancelledError

            raise JobCancelledError()

    async def _call_llm_with_error_report(
        self,
        messages: list,
        filename: str,
        max_retry_count: int = 3,
        tag: str = "",
        kind: str = "llm",
    ) -> tuple:
        """单次 LLM 调用 + 统一运行态错误上报（元数据类引擎共用）。

        成功返回 ``(rsp, token)``；失败时记录 LOGGER.error（含 exc_info）并上报
        运行态（kind=llm，供工作台"最近错误"卡片），返回 ``(None, None)``，
        由调用方按空响应处理（如 _parse_meta(rsp or "") 返回 None 后走失败分支）。

        注意：JobCancelledError 不被本方法截获，会沿调用栈上抛（与翻译轮一致），
        保证取消任务不被误记成 LLM 调用失败。
        """
        try:
            return await self.ask_chatbot(
                messages=messages,
                file_name=filename,
                max_retry_count=max_retry_count,
            )
        except Exception as e:
            from GalTransl.Service import JobCancelledError

            if isinstance(e, JobCancelledError):
                raise
            LOGGER.error(
                f"[{tag}] {filename} LLM 请求失败：{type(e).__name__}: {e}",
                exc_info=True,
            )
            self._record_runtime_error(
                kind=kind,
                message=f"{type(e).__name__}: {e}",
                filename=filename,
                index_range="-",
                level="error",
            )
            return None, None

    def _build_guideline_block(self) -> str:
        """按 _inject_guideline 开关构建翻译规范注入块（带标题；关闭或为空时返回空串）。

        仅元数据类后端使用（ForFileMetaData / ForBatchMetaData /
        ForGlobalPrompt 及其子类 ForRouteAnalysis / ForGlobalAnalysis），
        ForGlobalPrompt 系子类共用 internals.forglobalprompt.inject_guideline。
        该开关**不作用于翻译轮与修复轮**
        （ForGalJsonTranslate、ForImproveTranslation、ForBRStation、ForJPResidue、
        ForBanWordFix），它们由 _build_prompt_request 默认裸替换
        pj_config.translation_guideline（无条件注入，无此开关）。
        """
        if getattr(self, "_inject_guideline", True):
            guideline = getattr(self.pj_config, "translation_guideline", "") or ""
        else:
            guideline = ""
        guideline = (guideline or "").strip()
        if guideline:
            return f"# 翻译规范\n{guideline}\n"
        return ""

    def _build_prompt_request(
        self,
        input_src: str,
        gptdict: str,
        plot_metadata: str = "",
        batch_metadata: str = "",
        translation_guideline: Optional[str] = None,
        global_prompt: str = "",
    ) -> str:
        """按统一占位符口径装配 user 提示词。

        Args:
            input_src: 待处理输入文本（替换 [Input]）。
            gptdict: 术语表（替换 [Glossary]）。
            plot_metadata: 文件级元数据块（替换 [plot_metadata]，默认空串清除占位符）。
            batch_metadata: 批次级元数据块（替换 [batch_metadata]，默认空串清除占位符）。
            translation_guideline: 翻译规范块；None 时使用
                ``pj_config.translation_guideline``（裸替换，翻译轮/修复轮默认行为）。
                子类（文件级/批次级/全局分析）可传入带标题或为空的规整块以覆盖。
            global_prompt: 全局提示词块（替换 [global_prompt]，默认空串清除占位符）。

        Returns:
            占位符替换后的提示词文本。
        """
        prompt_req = self.trans_prompt
        if translation_guideline is None:
            guideline = self.pj_config.translation_guideline
        else:
            guideline = translation_guideline

        # 注入块清单（0.5.0）：占位符 -> (值, 开关键)。开关关闭时按空串替换，
        # 占位符仍被清除（等价于该块「不注入」），模板结构不被破坏。
        blocks = self._prompt_block_values(
            input_src=input_src,
            gptdict=gptdict,
            plot_metadata=plot_metadata,
            batch_metadata=batch_metadata,
            guideline=guideline,
            global_prompt=global_prompt,
        )
        for placeholder, value in blocks:
            prompt_req = prompt_req.replace(placeholder, value)
        return prompt_req

    def _prompt_block_values(
        self,
        input_src: str,
        gptdict: str,
        plot_metadata: str,
        batch_metadata: str,
        guideline: str,
        global_prompt: str,
    ) -> List[Tuple[str, str]]:
        """返回 (占位符, 替换值) 清单，按块开关决定各块是否为空串。

        开关读取自 ``internals.promptBlocks.<name>``，**默认全部为 True**，
        故未配置任何开关时行为与 0.5.0 之前完全一致（零回归）。

        `[Input]` / `[SourceLang]` / `[TargetLang]` 为功能性占位符，不参与
        开关（关闭会让提示词失去待译内容或语言约束），恒按原值替换。
        """
        # 块名 -> (占位符, 值)；顺序即替换顺序，不影响结果（各占位符互不包含）
        toggles = self._prompt_block_toggles()
        return [
            ("[translation_guideline]", guideline if toggles["translationGuideline"] else ""),
            ("[Glossary]", gptdict if toggles["glossary"] else ""),
            ("[plot_metadata]", plot_metadata if toggles["plotMetadata"] else ""),
            ("[batch_metadata]", batch_metadata if toggles["batchMetadata"] else ""),
            ("[global_prompt]", global_prompt if toggles["globalPrompt"] else ""),
            ("[Input]", input_src),
            ("[SourceLang]", self.source_lang),
            ("[TargetLang]", self.target_lang),
        ]

    def _prompt_block_toggles(self) -> Dict[str, bool]:
        """读取注入块开关（``internals.promptBlocks`` 段）；缺省全部 True。

        每引擎实例构造时缓存一次，避免每轮提示词拼装都走配置查找。
        配置对象可能是不带 ``getKey`` 的 duck-typed 桩（测试/嵌入场景），
        此时一律取默认值（全开），等价于 0.5.0 之前的行为。
        """
        cached = getattr(self, "_prompt_block_toggles_cache", None)
        if cached is not None:
            return cached
        get_key = getattr(self.pj_config, "getKey", None)
        toggles: Dict[str, bool] = {}
        for name, default in PROMPT_BLOCK_DEFAULTS.items():
            if get_key is None:
                toggles[name] = default
                continue
            raw = get_key(f"internals.promptBlocks.{name}", default)
            toggles[name] = coerce_bool(raw, default=default)
        self._prompt_block_toggles_cache = toggles
        return toggles

    async def _interruptible_sleep(self, seconds: float) -> None:
        """Sleep that can be interrupted by stop_event.

        Instead of blocking for the full duration, we check every 0.5s
        so that a stop request is honoured promptly.
        """
        remaining = seconds
        while remaining > 0:
            if self._is_stop_requested(self.pj_config):
                from GalTransl.Service import JobCancelledError
                raise JobCancelledError()
            chunk = min(remaining, 0.5)
            await asyncio.sleep(chunk)
            remaining -= chunk

    async def _wait_for_global_rpm_slot(self) -> None:
        if self.global_request_rpm <= 0:
            return

        global _GLOBAL_NEXT_ALLOWED_TS
        interval = 60.0 / float(self.global_request_rpm)
        wait_seconds = 0.0

        with _GLOBAL_RPM_LOCK:
            now = time.monotonic()
            if now >= _GLOBAL_NEXT_ALLOWED_TS:
                _GLOBAL_NEXT_ALLOWED_TS = now + interval
                wait_seconds = 0.0
            else:
                wait_seconds = _GLOBAL_NEXT_ALLOWED_TS - now
                _GLOBAL_NEXT_ALLOWED_TS = _GLOBAL_NEXT_ALLOWED_TS + interval

        if wait_seconds > 0:
            LOGGER.debug(
                f"[并发] rpm 限速 {self.global_request_rpm}/min，等待 {wait_seconds:.2f}s"
            )
            if wait_seconds > 5:
                LOGGER.info(
                    f"[并发] rpm 限速等待较长：{wait_seconds:.1f}s（上限 {self.global_request_rpm}/min）"
                )
            await self._interruptible_sleep(wait_seconds)

    def _record_request_health(
        self, latency_seconds: float, is_rate_limited: bool, ttft_seconds: float | None = None
    ) -> None:
        try:
            self.request_health_metrics.record(latency_seconds, is_rate_limited, ttft_seconds=ttft_seconds)
        except Exception:
            return

    @property
    def runtime_project_dir(self) -> str:
        """当前任务的项目根目录（服务端模式下优先取 runtime_project_dir）。"""
        return getattr(
            self.pj_config, "runtime_project_dir", None
        ) or self.pj_config.getProjectDir()

    def _record_runtime_error(
        self,
        kind: str,
        message: str,
        filename: str = "",
        index_range: str = "",
        model: Optional[str] = None,
        level: str = "error",
        retry_count: Optional[int] = None,
        sleep_seconds: Optional[float] = None,
    ) -> None:
        """统一运行态错误上报（工作台"最近错误"卡片），失败静默。"""
        try:
            from GalTransl.server import record_runtime_error

            record_runtime_error(
                self.runtime_project_dir,
                kind=kind,
                message=message,
                filename=filename,
                index_range=index_range,
                model=model or self.get_last_chatbot_model(),
                level=level,
                retry_count=retry_count,
                sleep_seconds=sleep_seconds,
            )
        except Exception:
            pass

    def _record_runtime_success(
        self,
        filename: str,
        *,
        index: int = 0,
        speaker: Optional[str] = None,
        source_preview: str = "",
        translation_preview: str = "",
        trans_by: str = "",
    ) -> None:
        """统一运行态成功上报（工作台"最近成功"卡片），失败静默。"""
        try:
            from GalTransl.server import record_runtime_success

            record_runtime_success(
                self.runtime_project_dir,
                filename=filename,
                index=index,
                speaker=speaker,
                source_preview=source_preview,
                translation_preview=translation_preview,
                trans_by=trans_by,
            )
        except Exception:
            pass

    @staticmethod
    def push_result_preview(
        config: CProjectConfig,
        text: str,
        note_only: bool = False,
        force: bool = False,
    ) -> None:
        """推送结果预览到翻译控制台"结果预览"面板（统一入口，失败静默）。

        worker 归属由 server_runtime 按 WORKER_ID_CTX 解析（非 worker 上下文写公共
        key "-1"）；note_only 表示说明性预览（已有真实结果时不覆盖），force 则强制覆盖。
        """
        if not text:
            return
        try:
            runtime_dir = getattr(config, "runtime_project_dir", None) or getattr(
                config, "getProjectDir", lambda: ""
            )()
            if not runtime_dir:
                return
            set_live_snippets(
                runtime_dir,
                translation_preview=text,
                note_only=note_only,
                force=force,
            )
        except Exception:
            pass

    def get_last_chatbot_model(self) -> str:
        """返回当前 task 最近一次 LLM 请求使用的模型名（多 worker 场景下按 task 隔离）。"""
        return _LAST_CHATBOT_MODEL_CTX.get()

    def get_last_chatbot_stream(self) -> bool:
        """返回当前 task 最近一次 LLM 请求是否为流式（多 worker 场景下按 task 隔离）。"""
        return _LAST_CHATBOT_STREAM_CTX.get()

    def _build_thinking_params(
        self, model_name: str
    ) -> tuple[dict[str, Any], Any, bool]:
        """按服务商生成思考参数，返回 (extra_body, reasoning_effort, thinking_on)。

        未配置任何思考参数（thinking_mode=default 且 effort/budget/extra_body 均空）时
        返回空体，请求体与旧版完全一致，保证向后兼容。
        """
        provider = getattr(self, "provider", "auto") or "auto"
        mode = getattr(self, "thinking_mode", "default") or "default"
        effort = (getattr(self, "reasoning_effort", "") or "").strip().lower()
        extra_raw = getattr(self, "extra_body_raw", "") or ""

        if provider == "auto":
            provider = _infer_provider(model_name)

        extra: dict[str, Any] = {}
        if extra_raw.strip():
            try:
                parsed = json.loads(extra_raw)
                if isinstance(parsed, dict):
                    extra.update(parsed)
            except Exception:
                LOGGER.warning(f"[thinking] 解析 extra_body JSON 失败，已忽略：{extra_raw}")

        eff: Any = NOT_GIVEN

        if mode == "off":
            # 显式关闭思考：仅支持关闭的平台发送关闭参数；
            # openai/grok 思考由模型名控制或不可关闭，不发送
            if provider == "deepseek":
                # DeepSeek 官方：thinking: {type: disabled}（经 extra_body）
                extra["thinking"] = {"type": "disabled"}
            elif provider == "qwen":
                # 阿里百炼官方：enable_thinking=false 关闭混合思考
                extra["enable_thinking"] = False
            elif provider == "zhipu":
                # 智谱官方：thinking: {type: disabled}
                extra["thinking"] = {"type": "disabled"}
            elif provider == "kimi":
                # Kimi 官方：kimi-k2.5/k2.6 支持 thinking.type=disabled；
                # k3/k2.7-code 不可关闭，交由平台返回或忽略
                extra["thinking"] = {"type": "disabled"}
            elif provider == "gemini":
                eff = "none"
            # anthropic：新版接口无统一关闭参数，交由模型默认（不发送）
        elif mode == "on":
            if provider == "deepseek":
                # DeepSeek 官方：thinking: {type: enabled}（经 extra_body）
                extra["thinking"] = {"type": "enabled"}
            elif provider == "qwen":
                # 阿里百炼官方：enable_thinking=true（qwen3 混合思考）
                extra["enable_thinking"] = True
            elif provider == "zhipu":
                extra["thinking"] = {"type": "enabled"}
            elif provider == "kimi":
                extra["thinking"] = {"type": "enabled"}
            elif provider == "anthropic":
                # Anthropic 官方（Opus 4.6+）：output_config.effort 控制思考深度
                extra["output_config"] = {"effort": effort if effort else "high"}
            # openai/grok/gemini：思考由模型名控制或默认开启，不发送开关参数

        # 思考强度：按平台与模型精确路由 reasoning_effort
        if effort:
            if provider == "grok" and "grok-4" in (model_name or "").lower():
                LOGGER.warning("[thinking] grok-4 不支持 reasoning_effort，已忽略")
            elif provider == "grok" and effort not in ("low", "high"):
                LOGGER.warning("[thinking] Grok 的 reasoning_effort 仅支持 low/high，已忽略")
            elif provider == "openai" and effort == "max":
                LOGGER.warning("[thinking] OpenAI 不支持 reasoning_effort=max，已忽略")
            elif provider == "gemini" and effort == "max":
                LOGGER.warning("[thinking] Gemini 不支持 reasoning_effort=max，已忽略")
            elif provider == "kimi" and "k3" not in (model_name or "").lower():
                LOGGER.warning("[thinking] 仅 kimi-k3 支持 reasoning_effort，已忽略")
            elif provider in ("openai", "gemini", "grok", "deepseek", "kimi"):
                eff = effort

        # 开启思考时禁用与推理冲突的参数（Grok/Kimi/DeepSeek 思考模式限制）
        thinking_on = mode == "on"
        return extra, eff, thinking_on

    def _peek_request_count_quota(self) -> None:
        """只读预检：配额已用满时立刻终止，不必先拿到在途名额。

        _check_request_count_quota 会先自增再判定，因此必须等到真正发请求前才调用；
        若只在拿到名额后判定，上游挂住时终止会被排队拖到墙钟量级。
        """
        if self.api_max_requests <= 0:
            return
        with self._rate_lock:
            count = self._request_count
        if count >= self.api_max_requests:
            from GalTransl.Service import JobCancelledError
            LOGGER.error(
                f"[{self.eng_type}] API 请求次数已达上限 {self.api_max_requests}，终止翻译流程"
            )
            raise JobCancelledError()

    def _check_request_count_quota(self) -> None:
        # 累计 API 请求次数达到上限则终止整个翻译流程（api_max_requests<=0 不限制）。
        if self.api_max_requests <= 0:
            return
        # 并发计数需加锁，避免多协程同时自增导致阈值判断不准确。
        with self._rate_lock:
            self._request_count += 1
            count = self._request_count
        if count > self.api_max_requests:
            from GalTransl.Service import JobCancelledError
            LOGGER.error(
                f"[{self.eng_type}] API 请求次数已达上限 {self.api_max_requests}，终止翻译流程"
            )
            raise JobCancelledError()

    async def _throttle_request_rate(self, throttle_key: Optional[Tuple[str, str]] = None) -> None:
        """两次 API 请求之间的最小间隔节流（api_min_interval_sec<=0 不限制）。

        时隙预占（与全局 RPM 限速同模式）：锁内原子分配本次最早发起时刻并前移
        时隙指针，锁外睡眠——并发协程按 interval 串行排队，不会同睡同醒成簇发请求。
        Args:
            throttle_key: (endpoint, token) 键，节流状态进程级共享（跨引擎实例统一限速）；
                缺省用实例级状态（单元测试与无 token 的兜底场景）。
        """
        interval = self.api_min_interval_sec
        if interval <= 0:
            return
        if throttle_key is not None:
            state = _get_min_interval_slot(*throttle_key)
        else:
            if self._min_interval_state is None:
                self._min_interval_state = _MinIntervalSlotState()
            state = self._min_interval_state
        now = time.monotonic()
        with state.lock:
            slot = max(state.next_slot_ts, now)
            state.next_slot_ts = slot + interval
        wait = slot - now
        if wait > 0:
            LOGGER.debug(f"[{self.eng_type}] API 请求节流，等待 {wait:.2f}s")
            await asyncio.sleep(wait)

    async def _wait_breaker_slot(self, domain: str) -> None:
        """熔断冷却期内暂停发起请求（可被 stop_event 打断）。"""
        if getattr(self, "api_breaker_threshold", 0) <= 0:
            return
        state = _get_breaker(domain)
        with state.lock:
            remain = state.open_until_ts - time.monotonic()
            should_notify = state.open_until_ts > state.notified_until
            if should_notify:
                state.notified_until = state.open_until_ts
        if remain <= 0:
            return
        if should_notify:
            LOGGER.warning(f"[熔断] {domain} 冷却中，等待 {remain:.1f}s 后恢复请求")
        else:
            LOGGER.debug(f"[熔断] {domain} 冷却中，剩余 {remain:.1f}s")
        await self._interruptible_sleep(remain)

    def _record_breaker_result(self, domain: str, ok: bool) -> None:
        """登记熔断结果：成功清零，连续服务端失败达阈值则开启冷却（阶梯翻倍，上限 8 倍）。"""
        threshold = getattr(self, "api_breaker_threshold", 0)
        if threshold <= 0:
            return
        cooldown = 0.0
        trip = 0
        state = _get_breaker(domain)
        with state.lock:
            if ok:
                state.consecutive_failures = 0
                state.trip_count = 0
                return
            if state.open_until_ts > time.monotonic():
                # 冷却期内仍在途的旧请求会陆续失败，不让它们把阶梯继续推高
                return
            state.consecutive_failures += 1
            if state.consecutive_failures < threshold:
                return
            state.consecutive_failures = 0
            base = getattr(self, "api_breaker_cooldown_sec", 0)
            if base > 0:
                cooldown = base * min(2 ** min(state.trip_count, 3), 8)
                state.open_until_ts = time.monotonic() + cooldown
            state.trip_count += 1
            trip = state.trip_count
        if cooldown > 0:
            LOGGER.warning(
                f"[熔断] {domain} 连续 {threshold} 次服务端错误，"
                f"暂停 {cooldown:g}s（第 {trip} 次触发）"
            )

    async def _wait_rate_limit_breaker_slot(self, domain: str) -> None:
        """持续限流冷却期内暂停发起请求（可被 stop_event 打断）。"""
        if getattr(self, "api_rate_limit_breaker_threshold", 0) <= 0:
            return
        state = _get_rate_limit_breaker(domain)
        with state.lock:
            remain = state.open_until_ts - time.monotonic()
            should_notify = state.open_until_ts > state.notified_until
            if should_notify:
                state.notified_until = state.open_until_ts
        if remain <= 0:
            return
        if should_notify:
            LOGGER.warning(f"[限流熔断] {domain} 持续 429 冷却中，等待 {remain:.1f}s 后恢复请求")
        else:
            LOGGER.debug(f"[限流熔断] {domain} 冷却中，剩余 {remain:.1f}s")
        await self._interruptible_sleep(remain)

    def _rate_limit_trip_reset_sec(self) -> float:
        """触发轮次的清零窗口：max(固定下限, 本配置下的最坏触发间隔)。

        最坏间隔 ≈ 满阶梯冷却(8×base) + 冷却后重新凑满阈值的退避时间
        （阈值×单次退避上限 2^8+1=257s）。窗口取小会让相邻触发的自然间隔
        覆盖它，阶梯升级与 maxTrips 终止在低并发场景失效。
        """
        threshold = getattr(self, "api_rate_limit_breaker_threshold", 0)
        cooldown = getattr(self, "api_rate_limit_breaker_cooldown_sec", 0)
        worst_gap = 9.0 * cooldown + max(threshold, 1) * 257.0
        return max(_RATE_LIMIT_TRIP_RESET_SEC, worst_gap)

    def _record_rate_limit_result(
        self, domain: str, outcome: str
    ) -> Optional[tuple[int, float]]:
        """登记持续限流熔断结果。

        outcome: "success"（成功）/ "rate_limited"（429）/ "other"（其他失败结果）。
        success 与 other 均打断纯 429 连击（success 另重置 trip_count）；连续 429
        达阈值则触发冷却（基础值按 1/2/4/8 倍阶梯翻倍），返回 (累计触发次数, 冷却秒数)，
        未触发返回 None。冷却期内旧在途请求的 429 不递增，避免冷却被余波续期。
        """
        threshold = getattr(self, "api_rate_limit_breaker_threshold", 0)
        if threshold <= 0:
            return None
        cooldown = 0.0
        trip: Optional[tuple[int, float]] = None
        state = _get_rate_limit_breaker(domain)
        with state.lock:
            if outcome != "rate_limited":
                state.consecutive_429 = 0
                if outcome == "success":
                    state.trip_count = 0
                return trip
            if state.open_until_ts > time.monotonic():
                # 冷却期内仍在途的旧请求会陆续报 429，不让它们把阶梯继续推高
                return trip
            state.consecutive_429 += 1
            if state.consecutive_429 < threshold:
                return trip
            now = time.monotonic()
            if now - state.last_trip_ts > self._rate_limit_trip_reset_sec():
                # 距上次触发较久（如服务端模式的新任务启动）：重新给足宽限轮次
                state.trip_count = 0
            state.last_trip_ts = now
            base = getattr(self, "api_rate_limit_breaker_cooldown_sec", 0)
            if base > 0:
                cooldown = base * min(2 ** min(state.trip_count, 3), 8)
                state.open_until_ts = now + cooldown
            state.trip_count += 1
            state.consecutive_429 = 0
            trip = (state.trip_count, cooldown)
        if cooldown > 0:
            LOGGER.warning(
                f"[限流熔断] {domain} 连续 {threshold} 次 429 限流，"
                f"暂停 {cooldown:g}s（第 {trip[0]} 次触发）"
            )
        return trip

    def _warn_rate_limit_throttled(
        self, domain: str, sleep_time: float, retry_after: float
    ) -> str:
        """429 节流告警：同域 60s 最多一条 WARNING——持续限流不再完全静默。

        返回告警文案（本次真的告警时），供运行态错误上报复用；被节流时返回空串。
        """
        state = _get_rate_limit_breaker(domain)
        now = time.monotonic()
        with state.lock:
            if now - state.last_warn_ts < 60.0:
                return ""
            state.last_warn_ts = now
        threshold = getattr(self, "api_rate_limit_breaker_threshold", 0)
        _ra = f"，遵循 Retry-After={retry_after:g}s" if retry_after > 0 else ""
        if threshold > 0:
            with state.lock:
                # 恰好越过阈值的轮次计数已被清零，此时显示阈值本身
                consecutive = state.consecutive_429 or threshold
            message = (
                f"[429 限流] {domain} 连续限流 {consecutive} 次"
                f"（冷却阈值 {threshold}），{sleep_time:g}s 后重试{_ra}"
            )
        else:
            message = f"[429 限流] {domain} 退避 {sleep_time:g}s 后重试（限流熔断已关闭）{_ra}"
        LOGGER.warning(message)
        return message

    # 错误率统计的最小样本量：样本过小（如仅 1~2 次请求）时错误率无统计意义，
    # 偶发网络抖动会导致早期误杀整个任务，故低于门槛时不判断。
    MIN_ERROR_RATE_SAMPLES = 20

    def _check_error_rate_quota(self) -> None:
        # 累计错误率（失败请求/总请求）超过上限则终止整个翻译流程（api_max_error_rate<=0 不限制）。
        # 与 RequestHealthMetrics 的限流统计(rate_limited)解耦：此处统计「API 调用抛异常」的失败（不含 429 限流）。
        if self.api_max_error_rate <= 0:
            return
        with self._rate_lock:
            total = self._total_requests
            failed = self._failed_requests
        if total < self.MIN_ERROR_RATE_SAMPLES:
            return
        error_rate = failed / total
        if error_rate >= self.api_max_error_rate:
            from GalTransl.Service import JobCancelledError
            LOGGER.error(
                f"[{self.eng_type}] API 错误率 {error_rate:.1%} 已超过上限 "
                f"{self.api_max_error_rate:.1%}（失败 {failed}/{total}），终止翻译流程"
            )
            raise JobCancelledError()

    async def ask_chatbot(
        self,
        prompt: str = "",
        system: str = "",
        messages: Optional[list[dict]] = None,
        temperature: Any = NOT_GIVEN,
        frequency_penalty: Any = NOT_GIVEN,
        top_p: Any = NOT_GIVEN,
        stream: Any = NOT_GIVEN,
        max_tokens: Any = NOT_GIVEN,
        reasoning_effort: Any = NOT_GIVEN,
        file_name: str = "",
        base_try_count: int = 0,
        stream_line_callback: Optional[Any] = None,
        max_retry_count: Optional[int] = None,
    ) -> tuple[str, COpenAIToken]:
        # 未显式传 max_retry_count 时使用实例默认预算 maxApiRetries（默认 6）
        if max_retry_count is None:
            max_retry_count = getattr(self, "max_api_retries", None)
        if max_retry_count is not None:
            max_retry_count = coerce_positive_int_strict(max_retry_count, 6)
        # api_try_count 驱动 token 轮换与退避指数（每次失败都递增）；
        # api_attempts 是尝试预算（429 限流不计入），两者独立计数
        api_try_count = base_try_count
        api_attempts = 0
        # 每次调用先复位请求状态：在首次尝试置位前就失败的调用（如取消、
        # tokenStrategy 非法），运行态上报不会再误挂上一个请求的模型名
        _LAST_CHATBOT_MODEL_CTX.set("")
        _LAST_CHATBOT_STREAM_CTX.set(False)
        client: AsyncOpenAI
        token: COpenAIToken
        client, token = random.choices(self.client_list, k=1)[0]
        if messages is None:
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ]

        # 实时推送「当前提示词」预览，使翻译控制台的提示词面板
        # 在执行任何后端时都能显示（不再局限于多轮对话后端）。
        # 取最后一条 user 消息内容作为“当前提示词”；多轮对话后端已在
        # ForGalJsonTranslate 中显式推送同一内容，此处为其他后端补齐。
        try:
            _runtime_dir = getattr(self.pj_config, "runtime_project_dir", None) or getattr(
                self.pj_config, "getProjectDir", lambda: ""
            )()
            _user_content = ""
            if messages:
                for _m in reversed(messages):
                    if _m.get("role") == "user":
                        _user_content = _m.get("content") or ""
                        break
            else:
                _user_content = prompt
            if _runtime_dir and _user_content:
                set_live_snippets(_runtime_dir, prompt_preview=_user_content, filename=file_name)
        except Exception:
            # 预览仅用于 UI 展示，任何异常都不应影响翻译主流程
            pass

        if "gemini" in token.model_name:
            temperature = NOT_GIVEN

        while True:
            # Check stop_event before each API attempt to make cancellation work during retry backoffs
            if self._is_stop_requested(self.pj_config):
                from GalTransl.Service import JobCancelledError
                raise JobCancelledError()

            request_started = time.monotonic()
            # except 路径引用这几个变量（赋值前抛出时不可未绑定）
            _call_trace = ""
            _pj_dir = ""
            _wall_started = request_started
            _wall_limit = getattr(self, "api_wall_timeout", 0)
            try:
                if self.tokenStrategy == "random":
                    if api_try_count % 2 == 0:
                        client, token = random.choices(self.client_list, k=1)[0]
                elif self.tokenStrategy == "fallback":
                    index = api_try_count % len(self.client_list)
                    client, token = self.client_list[index]
                else:
                    raise ValueError("tokenStrategy must be random or fallback")
                is_stream=stream if stream != NOT_GIVEN else token.stream
                _LAST_CHATBOT_STREAM_CTX.set(bool(is_stream))
                _LAST_CHATBOT_MODEL_CTX.set(getattr(token, "model_name", ""))
                LOGGER.debug(f"Call {token.domain} withs token {token.maskToken()}")

                # ── API 调用日志：记录请求信息 ──
                try:
                    _pj_dir = getattr(self.pj_config, "runtime_project_dir",
                                      self.pj_config.getProjectDir())
                except Exception:
                    _pj_dir = ""
                if _pj_dir:
                    _prompt_snip = ""
                    try:
                        _prompt_snip = str(messages[-1]["content"]) if messages else str(prompt)
                    except Exception:
                        pass
                    _call_trace = api_logger.begin(
                        _pj_dir,
                        backend=self.eng_type,
                        file=file_name,
                        model=token.model_name,
                        endpoint=token.domain,
                        stream=bool(is_stream),
                        prompt_preview=_prompt_snip,
                    )

                # 后端级调用限制：预检配额 → 熔断 → 限流熔断 → RPM → 节流 → 计数并判定。
                # 预检放在熔断/节流之前：配额已满时不必等熔断冷却或节流就终止。
                self._peek_request_count_quota()
                # 熔断优先于节流：上游已不可用时先整体冷静，不占发起时隙
                await self._wait_breaker_slot(token.domain)
                await self._wait_rate_limit_breaker_slot(token.domain)
                await self._wait_for_global_rpm_slot()

                await self._throttle_request_rate((token.domain, token.token))
                self._check_request_count_quota()
                _wall_started = time.monotonic()

                # Create the API call as a task so we can cancel it if
                # the user requests a stop while the request is in-flight.
                # 仅本次调用首轮打印，重试轮不再逐次刷屏
                if api_try_count == base_try_count:
                    LOGGER.info(f"[api] apiTimeout={self.api_timeout}s（流式分片间隔超时）")
                # 按服务商生成思考参数（未配置时返回空体，向后兼容）
                extra_body, thinking_effort, thinking_on = self._build_thinking_params(
                    token.model_name
                )
                eff = reasoning_effort if reasoning_effort != NOT_GIVEN else thinking_effort
                api_task = asyncio.ensure_future(
                    client.chat.completions.create(
                        model=token.model_name,
                        messages=messages,
                        stream=is_stream,
                        # 思考模式下禁用与推理冲突的参数（Grok/Kimi/DeepSeek 限制）
                        temperature=NOT_GIVEN if thinking_on else temperature,
                        frequency_penalty=NOT_GIVEN if thinking_on else frequency_penalty,
                        top_p=NOT_GIVEN if thinking_on else top_p,
                        max_tokens=max_tokens,
                        timeout=self.api_timeout,
                        reasoning_effort=eff,
                        extra_body=extra_body if extra_body else None,
                    )
                )

                # 流式首字状态灯：请求已发起，等待首个正文分片
                try:
                    if _pj_dir and is_stream:
                        set_ttft_state(
                            _pj_dir, "WAITING", worker_id=WORKER_ID_CTX.get(),
                            model=token.model_name,
                        )
                except Exception:
                    pass

                # Poll stop_event while waiting; detect stop within 0.5s even when endpoint is slow
                while not api_task.done():
                    if self._is_stop_requested(self.pj_config):
                        api_task.cancel()
                        with suppress(BaseException):
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(api_task), timeout=2.0
                                )
                            except (asyncio.TimeoutError, asyncio.CancelledError):
                                pass
                        from GalTransl.Service import JobCancelledError
                        raise JobCancelledError()
                    if (
                        _wall_limit > 0
                        and time.monotonic() - _wall_started > _wall_limit
                    ):
                        # 墙钟兜底：流式 apiTimeout 只约束 chunk 间隔，长等待可无限拖
                        api_task.cancel()
                        with suppress(BaseException):
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(api_task), timeout=2.0
                                )
                            except asyncio.TimeoutError:
                                LOGGER.warning(
                                    "墙钟超时后取消请求未在 2s 内完成，连接可能残留"
                                )
                            except asyncio.CancelledError:
                                pass
                        raise APIWallTimeoutError(
                            f"请求发出后 {_wall_limit:g}s 内未收到完整回复，已主动断开连接"
                        )
                    done, _ = await asyncio.wait({api_task}, timeout=0.5)
                    if done:
                        break

                response = api_task.result()
                result = ""
                lastline = ""
                reasoning_result = ""
                _ttft_ms: float | None = None  # 流式首字响应时间（毫秒），未收到为 None
                if is_stream:
                    stream_abort_requested = False
                    stream_line_buffer = ""
                    stream_completed = False
                    try:
                        async for chunk in response:
                            # Check stop in the middle of streaming so we don't
                            # have to wait for the entire stream to finish.
                            if self._is_stop_requested(self.pj_config):
                                stream_abort_requested = True
                                from GalTransl.Service import JobCancelledError
                                raise JobCancelledError()
                            if (
                                _wall_limit > 0
                                and time.monotonic() - _wall_started > _wall_limit
                            ):
                                # finally 会 aclose 流，服务端能及时感知客户端离开
                                raise APIWallTimeoutError(
                                    f"回复已开始接收，但 {_wall_limit:g}s 内未接收完整，已主动断开连接"
                                )
                            if not chunk.choices:
                                continue
                            if hasattr(chunk.choices[0].delta, "reasoning_content"):
                                _reasoning_piece = (
                                    chunk.choices[0].delta.reasoning_content or ""
                                )
                                reasoning_result = reasoning_result + _reasoning_piece
                                lastline = lastline + _reasoning_piece
                            if hasattr(chunk.choices[0].delta, "content"):
                                content_piece = chunk.choices[0].delta.content or ""
                                # 首个非空正文分片到达：记录 TTFT 并点亮首字灯
                                if content_piece and _ttft_ms is None:
                                    _ttft_ms = (time.monotonic() - _wall_started) * 1000
                                    try:
                                        if _pj_dir:
                                            set_ttft_state(
                                                _pj_dir, "FIRST_TOKEN",
                                                worker_id=WORKER_ID_CTX.get(),
                                                ttft_ms=_ttft_ms,
                                                model=token.model_name,
                                            )
                                    except Exception:
                                        pass
                                result = result + content_piece
                                lastline = lastline + content_piece
                                stream_line_buffer += content_piece
                                if stream_line_callback and "\n" in stream_line_buffer:
                                    line_parts = stream_line_buffer.split("\n")
                                    finished_lines = line_parts[:-1]
                                    stream_line_buffer = line_parts[-1]
                                    try:
                                        callback_result = stream_line_callback(
                                            finished_lines, False
                                        )
                                        if callback_result is False:
                                            stream_abort_requested = True
                                            break
                                    except Exception:
                                        pass
                            if "\n" in lastline:
                                if should_print_translation_logs(self.pj_config) and self.pj_config.active_workers == 1:
                                    lastline_sp = lastline.split("\n")
                                    print("\n".join(lastline_sp[:-1]))
                                    lastline = lastline_sp[-1]
                        stream_completed = True
                        if stream_line_callback and stream_line_buffer:
                            try:
                                callback_result = stream_line_callback(
                                    [stream_line_buffer], True
                                )
                                if callback_result is False:
                                    stream_abort_requested = True
                            except Exception:
                                pass
                    finally:
                        if not stream_completed or stream_abort_requested:
                            close_stream = getattr(response, "aclose", None)
                            if callable(close_stream):
                                try:
                                    await asyncio.wait_for(close_stream(), timeout=3.0)
                                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                                    pass
                else:
                    try:
                        _msg = response.choices[0].message
                        result = _msg.content
                        reasoning_result = getattr(
                            _msg, "reasoning_content", None
                        ) or ""
                    except Exception:
                        raise ValueError(
                            "response.choices[0].message.content is None, no_candidates"
                        )
                    if not isinstance(result, str) or result.strip() == "":
                        raise ValueError(
                            "response.choices[0].message.content is empty"
                        )
                self._record_request_health(
                    time.monotonic() - _wall_started,
                    is_rate_limited=False,
                    ttft_seconds=(_ttft_ms / 1000.0) if _ttft_ms is not None else None,
                )
                # 先累加总请求数，再判断错误率（与失败路径口径一致）
                with self._rate_lock:
                    self._total_requests += 1
                # 错误率超阈值时终止整个翻译流程
                self._check_error_rate_quota()
                # ── API 调用日志：成功 ──
                if _call_trace:
                    _lat = (time.monotonic() - _wall_started) * 1000
                    _pt, _ct = 0, 0
                    try:
                        _usage = getattr(response, "usage", None)
                        if _usage:
                            _pt = getattr(_usage, "prompt_tokens", 0) or 0
                            _ct = getattr(_usage, "completion_tokens", 0) or 0
                    except Exception:
                        pass
                    api_logger.record(
                        _call_trace, status="success", latency_ms=_lat,
                        retry_count=api_attempts, prompt_tokens=_pt,
                        completion_tokens=_ct,
                        response_preview=result or "",
                        reasoning=reasoning_result,
                        ttft_ms=_ttft_ms,
                    )
                # 请求成功返回：进入完成态，ttft_ms/model 沿用继承逻辑保留，供前端展示「已完成 + 耗时」
                try:
                    if _pj_dir:
                        set_ttft_state(
                            _pj_dir, "COMPLETED", worker_id=WORKER_ID_CTX.get(),
                        )
                except Exception:
                    pass
                failure_counts = getattr(self, "_client_failure_counts", None)
                if failure_counts is not None:
                    failure_counts.pop(client, None)
                self._record_breaker_result(token.domain, True)
                self._record_rate_limit_result(token.domain, "success")
                return result, token
            except Exception as e:
                # 配额终止信号（次数/错误率超限）直接穿透，避免被当作失败重复记账。
                # 该信号来自 try 内的 _check_request_count_quota/_check_error_rate_quota，
                # 冒泡到此处被捕获为 e，需立即重抛，不计入错误率统计。
                from GalTransl.Service import JobCancelledError
                if isinstance(e, JobCancelledError):
                    if _call_trace:
                        _lat = (time.monotonic() - _wall_started) * 1000
                        api_logger.record(
                            _call_trace, status="cancelled", latency_ms=_lat,
                            retry_count=api_attempts, error=str(e),
                        )
                    try:
                        if _pj_dir:
                            set_ttft_state(
                                _pj_dir, "CANCELLED", worker_id=WORKER_ID_CTX.get(),
                            )
                    except Exception:
                        pass
                    raise
                is_rate_limited = isinstance(e, RateLimitError)
                # 持续限流熔断记账：任一非 429 结果都会打断「纯 429 连击」
                if is_rate_limited:
                    rl_trip = self._record_rate_limit_result(token.domain, "rate_limited")
                else:
                    self._record_rate_limit_result(token.domain, "other")
                # 限流响应的 Retry-After：只认数值秒格式（HTTP-date 等无法解析的格式回退
                # 本地退避），服务端明确给出的恢复时间优先于本地猜测
                retry_after = 0.0
                if is_rate_limited:
                    _rl_response = getattr(e, "response", None)
                    _rl_raw = None
                    try:
                        _rl_headers = getattr(_rl_response, "headers", None)
                        if _rl_headers is not None:
                            _rl_raw = _rl_headers.get("retry-after")
                    except Exception:
                        _rl_raw = None
                    if _rl_raw:
                        try:
                            retry_after = min(max(float(_rl_raw), 0.0), 3600.0)
                        except (TypeError, ValueError):
                            retry_after = 0.0
                # 熔断计数：只认服务端不可用（5xx/连接中断/墙钟超时），429 不计
                if BaseEngine._is_server_side_error(e):
                    self._record_breaker_result(token.domain, False)
                self._record_request_health(
                    time.monotonic() - _wall_started,
                    is_rate_limited=is_rate_limited,
                )
                with self._rate_lock:
                    self._total_requests += 1
                    # 429 限流(is_rate_limited)属于正常速率约束，不计入错误率失败统计
                    if not is_rate_limited:
                        self._failed_requests += 1
                # 错误率超阈值时终止整个翻译流程
                self._check_error_rate_quota()

                # 400 + 上下文超限：输入确定性超过模型上限，重试必然复现，
                # 在进入通用退避重试前短路，直接失败并给出可读原因
                if BaseEngine._is_context_limit_error(e):
                    _fname_tag = (
                        f"[{file_name}]" if file_name and file_name[:1] != "[" else file_name
                    )
                    if _call_trace:
                        _lat = (time.monotonic() - _wall_started) * 1000
                        api_logger.record(
                            _call_trace, status="failed", latency_ms=_lat,
                            retry_count=api_attempts + 1, error=(str(e) or "")[:2000],
                        )
                    _msg = (
                        "输入内容超出模型上下文上限（400: context limit），"
                        "重试无法恢复；请调大 maxInputChars 或分文件发送后重试"
                    )
                    LOGGER.error(f"[{self.eng_type}]{_fname_tag} {_msg}")
                    self._record_runtime_error(
                        kind="api",
                        message=_msg,
                        filename=file_name,
                        model=getattr(token, "model_name", "") or None,
                        level="error",
                        retry_count=api_attempts + 1,
                    )
                    raise RuntimeError(
                        f"ask_chatbot 直接失败（输入超出模型上下文上限，重试无法恢复；"
                        f"请调大 maxInputChars 或分文件发送）: {type(e).__name__}: {e}"
                    ) from e

                # 连续传输错误计数：达到阈值重建该客户端（全新连接池）后再重试；
                # 放在熔断检查之后，任务被熔断终止时不必白建客户端。
                if BaseEngine._is_transport_error(e):
                    failure_counts = getattr(self, "_client_failure_counts", None)
                    if failure_counts is not None:
                        failure_counts[client] = failure_counts.get(client, 0) + 1
                        if failure_counts[client] >= 3:
                            # 先记住失败客户端：回收成功后 client 变量会指向新客户端
                            failed_client = client
                            try:
                                replacement = await self._recycle_failed_client(client, token)
                                if replacement is not None:
                                    client = replacement
                            except Exception:
                                LOGGER.debug("刷新失败的 API 客户端时出错", exc_info=True)
                            failure_counts.pop(failed_client, None)

                # 流式首字状态灯：限流/异常触发重试，状态复位回 WAITING（新请求重新计时）
                try:
                    if _pj_dir and is_stream:
                        set_ttft_state(
                            _pj_dir, "RETRYING", worker_id=WORKER_ID_CTX.get(),
                            model=token.model_name,
                        )
                except Exception:
                    pass

                api_try_count += 1
                if not is_rate_limited:
                    # 429 限流是暂时性速率约束，不消耗尝试预算，仅退避后重试
                    api_attempts += 1
                    if max_retry_count is not None and api_attempts >= max_retry_count:
                        # ── API 调用日志：达到尝试上限 ──
                        if _call_trace:
                            _lat = (time.monotonic() - _wall_started) * 1000
                            api_logger.record(
                                _call_trace, status="failed", latency_ms=_lat,
                                retry_count=api_attempts, error=str(e),
                            )
                        raise RuntimeError(
                            f"ask_chatbot reached retry limit ({max_retry_count}): "
                            f"{type(e).__name__}: {e}"
                        ) from e

                # gemini no_candidates
                if "candidates" in str(e) and api_try_count > 1:
                    # ── API 调用日志：Gemini 空响应 ──
                    if _call_trace:
                        _lat = (time.monotonic() - _wall_started) * 1000
                        api_logger.record(
                            _call_trace, status="failed", latency_ms=_lat,
                            retry_count=api_attempts, error=str(e),
                        )
                    return "", token
                if self.apiErrorWait >= 0:
                    sleep_time = self.apiErrorWait + random.random()
                else:
                    # https://aws.amazon.com/cn/blogs/architecture/exponential-backoff-and-jitter/
                    # 指数封顶 2^8=256s：持续限流（429 不消耗尝试预算、退避持续走指数）时
                    # 把重试间隔拉长到分钟级，避免以高频持续敲已被限流的上游
                    sleep_time = 2 ** min(api_try_count, 8)
                    sleep_time = random.randint(0, sleep_time)
                # 所有重试基础等待 1s：抖动摇出 0 时也至少隔 1 秒再请求，避免立即齐射
                sleep_time += 1.0

                if len(self.client_list) > 1:
                    token_info = f"[{token.maskToken()}]"
                else:
                    token_info = ""

                if is_rate_limited:
                    # ── API 调用日志：429 单独记 status，限流从 api_calls 可见（终止轮也要落盘，先记录再终止）──
                    if _call_trace:
                        _lat = (time.monotonic() - _wall_started) * 1000
                        api_logger.record(
                            _call_trace, status="rate_limited", latency_ms=_lat,
                            retry_count=api_attempts, error=(str(e) or "")[:2000],
                        )
                    # 持续限流熔断：冷却轮次用尽仍持续 429 则明确报错终止，不再无限空转
                    if rl_trip is not None:
                        _rl_trips, _rl_cooldown = rl_trip
                        if (
                            self.api_rate_limit_breaker_max_trips > 0
                            and _rl_trips > self.api_rate_limit_breaker_max_trips
                        ):
                            _msg = (
                                f"API 持续限流（429）经 {_rl_trips - 1} 轮冷却仍未恢复，终止翻译流程；"
                                f"请检查 key 配额/中转站限流策略，或降低并发后重试"
                            )
                            LOGGER.error(f"[{self.eng_type}] {_msg}")
                            self._record_runtime_error(
                                kind="api",
                                message=_msg,
                                level="error",
                                retry_count=api_attempts,
                                sleep_seconds=float(_rl_cooldown),
                            )
                            raise JobCancelledError()
                    # 服务端明确给出的恢复时间优先于本地退避猜测
                    if retry_after > 0:
                        sleep_time = max(sleep_time, retry_after)
                    LOGGER.debug(
                        f"[429 限流]{token_info}{file_name} 退避 {sleep_time:g}s 后重试"
                        + (f"（遵循 Retry-After={retry_after:g}s）" if retry_after > 0 else "")
                    )
                    _rl_warn = self._warn_rate_limit_throttled(token.domain, sleep_time, retry_after)
                    if _rl_warn:
                        self._record_runtime_error(
                            kind="api",
                            message=_rl_warn,
                            level="warning",
                            retry_count=api_attempts,
                            sleep_seconds=float(sleep_time),
                        )
                    # bar 仅在翻译阶段/GenDic 赋值；元数据引擎独立运行无 bar，判空避免 AttributeError 打断退避重试
                    bar = getattr(self.pj_config, "bar", None)
                    if bar is not None:
                        bar.text(
                            "-> 检测到频率限制(429 RateLimitError)，翻译仍在进行中但速度将受影响..."
                        )
                else:
                    if file_name != "" and file_name[:1] != "[":
                        file_name = f"[{file_name}]"
                    raw_file_name = file_name[1:-1] if file_name.startswith("[") and file_name.endswith("]") else file_name
                    error_parts = []
                    exception_type = type(e).__name__
                    exception_text = str(e).strip()
                    if exception_text:
                        error_parts.append(f"{exception_type}: {exception_text}")
                    else:
                        error_parts.append(exception_type)

                    api_error_text = ""
                    try:
                        raw_api_error = response.model_extra.get("error")
                        if isinstance(raw_api_error, dict):
                            api_error_text = str(
                                raw_api_error.get("message")
                                or raw_api_error.get("code")
                                or raw_api_error
                            ).strip()
                        elif raw_api_error is not None:
                            api_error_text = str(raw_api_error).strip()
                    except Exception:
                        pass

                    if api_error_text:
                        error_parts.append(f"API返回: {api_error_text}")

                    message_text = " | ".join(part for part in error_parts if part)
                    message_text = f"{message_text} | {sleep_time:g}s 后自动重试"
                    # ── API 调用日志：可重试错误 ──
                    if _call_trace:
                        _lat = (time.monotonic() - _wall_started) * 1000
                        api_logger.record(
                            _call_trace, status="error", latency_ms=_lat,
                            retry_count=api_attempts,
                            error=(str(e) or "")[:2000],
                        )
                    LOGGER.warning(
                        f"[API Error]{token_info}{file_name} {message_text}"
                    )

                    self._record_runtime_error(
                        kind="api",
                        message=message_text,
                        filename=raw_file_name,
                        retry_count=api_attempts,
                        model=getattr(token, "model_name", "") or None,
                        sleep_seconds=float(sleep_time),
                        level="warning",
                    )

            await self._interruptible_sleep(sleep_time)

    def clean_up(self) -> None:
        pass

    async def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True

        clients = [client for client, _ in getattr(self, "client_list", [])]
        clients.extend(getattr(self, "_retired_clients", []))
        seen_clients: set[int] = set()
        for client in clients:
            if id(client) in seen_clients:
                continue
            seen_clients.add(id(client))
            if client is None:
                continue

            close_callable = getattr(client, "close", None)
            if callable(close_callable):
                try:
                    maybe_coro = close_callable()
                    if asyncio.iscoroutine(maybe_coro):
                        try:
                            await asyncio.wait_for(maybe_coro, timeout=3.0)
                        except (asyncio.TimeoutError, asyncio.CancelledError):
                            pass
                    continue
                except Exception:
                    pass

            aclose_callable = getattr(client, "aclose", None)
            if callable(aclose_callable):
                try:
                    maybe_coro = aclose_callable()
                    if asyncio.iscoroutine(maybe_coro):
                        try:
                            await asyncio.wait_for(maybe_coro, timeout=3.0)
                        except (asyncio.TimeoutError, asyncio.CancelledError):
                            pass
                except Exception:
                    pass

        retired_clients = getattr(self, "_retired_clients", None)
        if retired_clients is not None:
            retired_clients.clear()
