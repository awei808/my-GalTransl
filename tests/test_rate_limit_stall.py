"""ask_chatbot 持续限流（429）路径：Retry-After 遵循、限流熔断冷却与终止、节流告警。

背景：429 不消耗尝试预算、不计入错误率配额、不触发服务端熔断，上游持续 429 时
任务原本会无限空转且完全静默。本文件验证三条兜底：Retry-After 优先于本地退避、
连续纯 429 达阈值后冷却/终止、60s 节流 WARNING。
"""
import threading
import unittest
from unittest.mock import patch

import httpx
from openai import RateLimitError

from GalTransl.Backend import BaseEngine as be
from GalTransl.Backend.BaseEngine import BaseEngine
from GalTransl.Service import JobCancelledError


class DummyToken:
    token = "sk-test"
    domain = "http://unit.test/v1"
    model_name = "test-model"
    stream = False

    def maskToken(self) -> str:
        return "sk-***"


class _FakeCompletions:
    def __init__(self, script: list):
        self.script = script  # 每次调用弹出下一个行为：Exception 实例或返回值
        self.calls = 0

    async def create(self, **kwargs):
        self.calls += 1
        action = self.script.pop(0)
        if isinstance(action, Exception):
            raise action
        return action


class _DummyResponse:
    def __init__(self):
        message = type("Message", (), {"content": "ok"})()
        choice = type("Choice", (), {"message": message})()
        self.choices = [choice]


def _rate_limit_error(retry_after: str = "") -> RateLimitError:
    headers = {"retry-after": retry_after} if retry_after else {}
    # openai 的 APIStatusError 会访问 response.request，构造时必须带上
    request = httpx.Request("POST", "http://unit.test/v1/chat/completions")
    return RateLimitError(
        "rate limited",
        response=httpx.Response(429, headers=headers, request=request),
        body=None,
    )


def _make_engine(
    api_error_wait: float,
    *,
    rl_threshold: int = 0,
    rl_cooldown: float = 120.0,
    rl_max_trips: int = 3,
) -> BaseEngine:
    engine = BaseEngine.__new__(BaseEngine)
    engine.pj_config = type("Cfg", (), {"stop_event": None})()
    engine.eng_type = "test"
    engine.client_list = []
    engine.tokenStrategy = "fallback"
    engine.global_request_rpm = 0
    engine.api_max_requests = 0
    engine.api_min_interval_sec = 0.0
    engine.api_max_error_rate = 0
    engine._total_requests = 0
    engine._failed_requests = 0
    engine._rate_lock = threading.Lock()
    engine.api_timeout = 1
    engine.apiErrorWait = api_error_wait
    engine.max_api_retries = 5
    engine.api_wall_timeout = 0
    engine.api_breaker_threshold = 0
    engine.api_breaker_cooldown_sec = 30
    engine.api_rate_limit_breaker_threshold = rl_threshold
    engine.api_rate_limit_breaker_cooldown_sec = rl_cooldown
    engine.api_rate_limit_breaker_max_trips = rl_max_trips
    engine._shutdown_done = False
    engine._client_failure_counts = {}
    engine._retired_clients = []
    engine._client_recycle_lock = None
    engine.proxyProvider = None
    return engine


class RateLimitStallTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        # 熔断状态是进程级共享的，逐用例清空避免互相污染
        with be._RATE_LIMIT_BREAKERS_LOCK:
            be._RATE_LIMIT_BREAKERS.clear()
        with be._BREAKERS_LOCK:
            be._BREAKERS.clear()

    async def _run(self, engine: BaseEngine, script: list) -> tuple[list[float], str]:
        token = DummyToken()
        completions = _FakeCompletions(script=script)
        client = type(
            "C1", (), {"chat": type("Chat", (), {"completions": completions})()}
        )()
        engine.client_list = [(client, token)]

        sleeps: list[float] = []

        async def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        engine._interruptible_sleep = _fake_sleep
        result, _used = await engine.ask_chatbot(
            messages=[{"role": "user", "content": "hi"}], file_name="t.json"
        )
        self.assertEqual(result, "ok")
        return sleeps, token.domain

    async def test_retry_after_integer_seconds_honored(self) -> None:
        # 服务端 Retry-After=90s 明确给出恢复时间，应压过本地指数退避（首试退避 1~3s）
        engine = _make_engine(-1.0)
        sleeps, _ = await self._run(
            engine, [_rate_limit_error("90"), _DummyResponse()]
        )
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 90.0)
        self.assertLess(sleeps[0], 91.0)

    async def test_retry_after_http_date_ignored(self) -> None:
        # HTTP-date 格式不解析，回退本地指数退避（首试 1~3s）
        engine = _make_engine(-1.0)
        sleeps, _ = await self._run(
            engine,
            [_rate_limit_error("Wed, 21 Oct 2015 07:28:00 GMT"), _DummyResponse()],
        )
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 1.0)
        self.assertLess(sleeps[0], 10.0)

    async def test_retry_after_capped_at_3600(self) -> None:
        # 异常大的 Retry-After 按 3600s 封顶，避免单条头部把任务挂起数小时
        engine = _make_engine(-1.0)
        sleeps, _ = await self._run(
            engine, [_rate_limit_error("99999"), _DummyResponse()]
        )
        self.assertEqual(len(sleeps), 1)
        self.assertLessEqual(sleeps[0], 3600.0)
        self.assertGreaterEqual(sleeps[0], 3600.0)

    async def test_rate_limit_breaker_trips_and_gates_next_attempt(self) -> None:
        # 连续 3 次纯 429 达阈值（20 默认太大，测试用 3）触发冷却，下次发起被闸门拦下
        engine = _make_engine(-1.0, rl_threshold=3, rl_cooldown=120.0, rl_max_trips=10)
        sleeps, domain = await self._run(
            engine,
            [_rate_limit_error(), _rate_limit_error(), _rate_limit_error(), _DummyResponse()],
        )
        self.assertEqual(len(sleeps), 4)
        # 前三次是本地指数退避，第四次发起前先等待熔断冷却剩余时间
        for seconds in sleeps[:3]:
            self.assertLess(seconds, 70.0)
        self.assertGreaterEqual(sleeps[3], 110.0)
        state = be._get_rate_limit_breaker(domain)
        self.assertGreater(state.open_until_ts, 0.0)

    async def test_rate_limit_breaker_terminates_after_max_trips(self) -> None:
        # cooldown=0 时闸门不生效，触发轮次连续累计：第 2 次触发 > maxTrips=1 → 明确终止
        engine = _make_engine(-1.0, rl_threshold=2, rl_cooldown=0.0, rl_max_trips=1)
        with self.assertRaises(JobCancelledError):
            await self._run(
                engine,
                [_rate_limit_error(), _rate_limit_error(), _rate_limit_error(), _rate_limit_error()],
            )
        self.assertEqual(be._get_rate_limit_breaker(DummyToken.domain).trip_count, 2)

    async def test_non_rate_limit_result_breaks_streak(self) -> None:
        # 429 与连接错误交替时纯 429 连击被打断：第 4 次才重新凑满阈值触发
        engine = _make_engine(-1.0, rl_threshold=2, rl_cooldown=120.0, rl_max_trips=0)
        sleeps, domain = await self._run(
            engine,
            [
                _rate_limit_error(),
                httpx.ConnectError("net"),
                _rate_limit_error(),
                _rate_limit_error(),
                _DummyResponse(),
            ],
        )
        self.assertEqual(len(sleeps), 5)
        # 前 4 次失败各有本地退避，第 5 次发起前先等待熔断冷却剩余时间
        for seconds in sleeps[:4]:
            self.assertLess(seconds, 70.0)
        self.assertGreaterEqual(sleeps[4], 110.0)
        self.assertGreater(be._get_rate_limit_breaker(domain).open_until_ts, 0.0)

    async def test_success_resets_trip_count(self) -> None:
        # 成功会清零触发轮次：触发→成功→再触发不累计为「第 2 轮」，
        # 否则 maxTrips=1 下第二次触发会直接终止任务
        engine = _make_engine(-1.0, rl_threshold=2, rl_cooldown=120.0, rl_max_trips=1)
        _sleeps, domain = await self._run(
            engine,
            [
                _rate_limit_error(),
                _rate_limit_error(),
                _DummyResponse(),
                _rate_limit_error(),
                _rate_limit_error(),
                _DummyResponse(),
            ],
        )
        self.assertEqual(be._get_rate_limit_breaker(domain).trip_count, 0)

    async def test_in_flight_429_during_cooldown_does_not_escalate(self) -> None:
        # 冷却期内旧在途请求的 429 不递增：后续闸门等待保持基础冷却时长，阶梯不翻倍
        engine = _make_engine(-1.0, rl_threshold=2, rl_cooldown=120.0, rl_max_trips=10)
        sleeps, domain = await self._run(
            engine,
            [
                _rate_limit_error(),
                _rate_limit_error(),
                _rate_limit_error(),
                _rate_limit_error(),
                _DummyResponse(),
            ],
        )
        self.assertEqual(len(sleeps), 7)
        # 睡眠序列交错：退避（0,1,3,5）/ 闸门冷却等待（2,4,6）
        for seconds in (sleeps[0], sleeps[1], sleeps[3], sleeps[5]):
            self.assertLess(seconds, 70.0)
        # 第 2 次失败触发冷却；其后每次发起都被闸门拦下，等待值应保持基础值 120s
        for seconds in (sleeps[2], sleeps[4], sleeps[6]):
            self.assertGreaterEqual(seconds, 110.0)
            self.assertLess(seconds, 130.0)

    async def test_throttled_warning_once_per_60s(self) -> None:
        # 持续 429 不再完全静默：60s 内同域只发一条 WARNING
        engine = _make_engine(-1.0)
        with patch.object(be, "LOGGER") as fake_logger:
            await self._run(engine, [_rate_limit_error(), _rate_limit_error(), _DummyResponse()])
        warnings = [
            c for c in fake_logger.warning.call_args_list if "429" in str(c.args)
        ]
        self.assertEqual(len(warnings), 1)


if __name__ == "__main__":
    unittest.main()
