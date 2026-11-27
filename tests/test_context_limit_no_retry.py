"""400 上下文超限：确定性失败不重试直接短路；普通 400 维持原有重试路径。"""
import unittest

import httpx

from GalTransl.Backend import BaseEngine as base_engine_module
from GalTransl.Backend.BaseEngine import BaseEngine
from openai import BadRequestError, RateLimitError

try:
    from test_client_recycle import (
        DummyToken,
        _FakeAsyncOpenAI,
        _FakeCompletions,
        _DummyResponse,
        _make_engine,
        _request,
    )
except ImportError:  # unittest 直跑（tests.test_xxx）时以包路径导入
    from tests.test_client_recycle import (
        DummyToken,
        _FakeAsyncOpenAI,
        _FakeCompletions,
        _DummyResponse,
        _make_engine,
        _request,
    )


def _bad_request(message: str) -> BadRequestError:
    return BadRequestError(
        f"Error code: 400 - {message}",
        response=httpx.Response(400, request=_request()),
        body=None,
    )


def _rate_limited(message: str = "429") -> RateLimitError:
    return RateLimitError(
        message, response=httpx.Response(429, request=_request()), body=None
    )


class _StubApiLogger:
    def __init__(self):
        self.records: list[dict] = []

    def begin(self, *args, **kwargs):
        return "trace"

    def record(self, trace, **kwargs):
        self.records.append(kwargs)


class ContextLimitErrorClassificationTests(unittest.TestCase):
    def test_marker_variants_match_on_400(self) -> None:
        for message in [
            "Input exceeds the context limit. Current input is 12345 tokens",
            "This model's maximum context length is 8192 tokens, however you "
            "requested 9000 tokens",
            "Invalid request: context_length_exceeded",
            "prompt is too long: context length exceeded",
        ]:
            self.assertTrue(
                BaseEngine._is_context_limit_error(_bad_request(message)), message
            )

    def test_httpx_status_error_without_status_code_attr_is_recognized(self) -> None:
        req = _request()
        resp = httpx.Response(400, request=req, text="Input exceeds the context limit")
        err = httpx.HTTPStatusError(
            "Error code: 400 - Input exceeds the context limit", request=req, response=resp
        )
        self.assertTrue(BaseEngine._is_context_limit_error(err))

    def test_non_matching_errors_are_not_context_limit(self) -> None:
        # 普通 400（参数/权限/内容策略等）不命中
        self.assertFalse(
            BaseEngine._is_context_limit_error(
                _bad_request("invalid request: missing required field")
            )
        )
        # 非 400 状态即便消息相似也不命中（如 429 限流）
        self.assertFalse(
            BaseEngine._is_context_limit_error(_rate_limited("maximum context length"))
        )
        # 无 HTTP 状态的普通异常不命中（仅凭消息不判定）
        self.assertFalse(
            BaseEngine._is_context_limit_error(ValueError("maximum context length"))
        )


class ContextLimitNoRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        _FakeAsyncOpenAI.instances = []
        self._orig_async_openai = base_engine_module.AsyncOpenAI
        base_engine_module.AsyncOpenAI = _FakeAsyncOpenAI

    def tearDown(self) -> None:
        base_engine_module.AsyncOpenAI = self._orig_async_openai

    async def test_context_limit_error_fails_immediately_without_retry(self) -> None:
        engine = _make_engine()
        engine.max_api_retries = 3
        token = DummyToken()
        completions = _FakeCompletions(
            script=[
                _bad_request("Input exceeds the context limit. Current input is "
                             "12345 tokens, exceeding the maximum"),
                _DummyResponse(),
            ]
        )
        client = type("C", (), {"chat": type("Chat", (), {"completions": completions})()})()
        engine.client_list = [(client, token)]

        with self.assertRaises(RuntimeError) as ctx:
            await engine.ask_chatbot(messages=[{"role": "user", "content": "hi"}])
        # 只尝试 1 次，不退避重试；错误信息带可读原因
        self.assertEqual(completions.calls, 1)
        self.assertIn("上下文", str(ctx.exception))
        self.assertIn("maxInputChars", str(ctx.exception))

    async def test_generic_400_still_retries(self) -> None:
        engine = _make_engine()
        engine.max_api_retries = 3
        token = DummyToken()
        completions = _FakeCompletions(
            script=[
                _bad_request("invalid request: missing required field"),
                _bad_request("invalid request: missing required field"),
                _DummyResponse(),
            ]
        )
        client = type("C", (), {"chat": type("Chat", (), {"completions": completions})()})()
        engine.client_list = [(client, token)]

        result, _ = await engine.ask_chatbot(messages=[{"role": "user", "content": "hi"}])
        self.assertEqual(result, "ok")
        self.assertEqual(completions.calls, 3)

    async def test_context_limit_failure_records_api_call_with_attempts(self) -> None:
        engine = _make_engine()
        engine.max_api_retries = 3
        engine.pj_config = type(
            "Cfg",
            (),
            {
                "stop_event": None,
                "runtime_project_dir": "proj",
                # getattr 默认参数会急切求值 getProjectDir，桩必须提供
                "getProjectDir": lambda self: "proj",
            },
        )()
        stub_logger = _StubApiLogger()
        orig_logger = base_engine_module.api_logger
        base_engine_module.api_logger = stub_logger
        try:
            token = DummyToken()
            completions = _FakeCompletions(
                script=[_bad_request("Input exceeds the context limit")]
            )
            client = type(
                "C", (), {"chat": type("Chat", (), {"completions": completions})()})()
            engine.client_list = [(client, token)]
            with self.assertRaises(RuntimeError):
                await engine.ask_chatbot(messages=[{"role": "user", "content": "hi"}])
        finally:
            base_engine_module.api_logger = orig_logger

        failed_records = [r for r in stub_logger.records if r.get("status") == "failed"]
        self.assertEqual(len(failed_records), 1)
        self.assertEqual(failed_records[0]["retry_count"], 1)


if __name__ == "__main__":
    unittest.main()
