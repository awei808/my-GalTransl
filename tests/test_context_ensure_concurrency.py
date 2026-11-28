# -*- coding: utf-8 -*-
"""context.py 惰性载入（ensure_*）的并发不变式测试。

并发模型结论：引擎实例按任务创建（llm_pipeline.py / llm_postprocess.py），
ensure_*/format_* 全部调用链都在任务自身事件循环的 worker 协程上
（LLMTranslate.py / llm_runtime._run_meta_worker_pool / llm_postprocess
均为 asyncio 协程池），不存在跨线程共享同一实例的调用方。
本组测试锁定两条防线：
  1. 运行时：同一事件循环内两个协程并发调用 ensure_*，同步载入不被打断，
     只应载入一次、各协程拿到一致结果（若有人在载入段误插 await，早返回的
     协程会拿到 None，本组断言即失败）；
  2. 静态：context.py 装配链路不得引入 async/await（防回归护栏，
     有意改造为 async 时应同步更新并发口径与本护栏）。
"""
import ast
import asyncio
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import GalTransl.Backend.context as context_module
from GalTransl.Backend.context import (
    ensure_global_prompt_loaded,
    ensure_plot_route_map_loaded,
    format_global_prompt_only,
)

_GP_MODULE = "GalTransl.Backend.ForGlobalPrompt"
_ROUTE_MODULE = "GalTransl.Backend.ForPlotRouteMap"


def _fake_global_prompt() -> dict:
    return {"剧情概述": "全局剧情概述文本"}


class _StubEngine:
    """最小引擎桩：context.py 只读写 pj_config 与 _global_prompt*/_plot_route_map*。"""

    def __init__(self) -> None:
        self.pj_config = None
        self._global_prompt = None
        self._global_prompt_loaded = False
        self._plot_route_map = None
        self._plot_route_map_loaded = False


class SlowLoader:
    """带计数的慢同步载入桩：阻塞 event loop，模拟不可打断的真实文件 IO。"""

    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result = _fake_global_prompt() if result is None else result
        self.error = error
        self.calls = 0

    def __call__(self, pj_config):
        self.calls += 1
        time.sleep(0.05)
        if self.error is not None:
            raise self.error
        return self.result


class EnsureGlobalPromptConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    """ensure_global_prompt_loaded：并发只载入一次 + 各路径语义。"""

    async def test_concurrent_ensure_loads_once_and_results_agree(self) -> None:
        engine = _StubEngine()
        loader = SlowLoader()

        async def _call() -> dict:
            ensure_global_prompt_loaded(engine, "T")
            return engine._global_prompt

        with patch(f"{_GP_MODULE}.load_global_prompt", loader):
            results = await asyncio.gather(_call(), _call())
        self.assertEqual(loader.calls, 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], _fake_global_prompt())
        self.assertTrue(engine._global_prompt_loaded)

    async def test_explicit_injected_prompt_skips_file_load(self) -> None:
        engine = _StubEngine()
        engine.pj_config = SimpleNamespace(global_prompt={"剧情概述": "注入版"})
        loader = SlowLoader()

        async def _call() -> None:
            ensure_global_prompt_loaded(engine, "T")

        with patch(f"{_GP_MODULE}.load_global_prompt", loader):
            await asyncio.gather(_call(), _call())
        self.assertEqual(loader.calls, 0)
        self.assertEqual(engine._global_prompt, {"剧情概述": "注入版"})
        self.assertTrue(engine._global_prompt_loaded)

    async def test_failure_path_sets_none_and_does_not_retry(self) -> None:
        engine = _StubEngine()
        loader = SlowLoader(error=RuntimeError("disk boom"))
        with patch(f"{_GP_MODULE}.load_global_prompt", loader):
            ensure_global_prompt_loaded(engine, "T")
            ensure_global_prompt_loaded(engine, "T")
        self.assertEqual(loader.calls, 1)
        self.assertIsNone(engine._global_prompt)
        self.assertTrue(engine._global_prompt_loaded)


class EnsurePlotRouteMapConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    """ensure_plot_route_map_loaded：并发只载入一次 + 失败路径语义。"""

    async def test_concurrent_ensure_loads_once(self) -> None:
        engine = _StubEngine()
        loader = SlowLoader(result={"路线归属": {}})

        async def _call() -> dict:
            ensure_plot_route_map_loaded(engine, "T")
            return engine._plot_route_map

        with patch(f"{_ROUTE_MODULE}.load_plot_route_map", loader):
            results = await asyncio.gather(_call(), _call())
        self.assertEqual(loader.calls, 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], {"路线归属": {}})
        self.assertTrue(engine._plot_route_map_loaded)

    async def test_failure_path_sets_none_and_does_not_retry(self) -> None:
        engine = _StubEngine()
        loader = SlowLoader(error=OSError("read boom"))
        with patch(f"{_ROUTE_MODULE}.load_plot_route_map", loader):
            ensure_plot_route_map_loaded(engine, "T")
            ensure_plot_route_map_loaded(engine, "T")
        self.assertEqual(loader.calls, 1)
        self.assertIsNone(engine._plot_route_map)
        self.assertTrue(engine._plot_route_map_loaded)


class FormatGlobalPromptOnlyConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    """format_global_prompt_only：并发装配结果一致且只触发一次载入。"""

    async def test_concurrent_format_blocks_are_identical(self) -> None:
        engine = _StubEngine()
        loader = SlowLoader()

        async def _call() -> str:
            return format_global_prompt_only(engine, "T")

        with patch(f"{_GP_MODULE}.load_global_prompt", loader):
            blocks = await asyncio.gather(_call(), _call())
        self.assertEqual(loader.calls, 1)
        self.assertIn("全局剧情概述文本", blocks[0])
        self.assertEqual(blocks[0], blocks[1])


class ContextSyncInvariantStaticTests(unittest.TestCase):
    """静态护栏：context.py 全部函数必须保持纯同步（不得出现 async/await）。"""

    def test_context_module_has_no_async_constructs(self) -> None:
        source = Path(context_module.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        offenders = [
            f"line {node.lineno}: {type(node).__name__}"
            for node in ast.walk(tree)
            if isinstance(
                node, (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith)
            )
        ]
        self.assertEqual(
            offenders,
            [],
            "context.py 装配链必须保持纯同步（单事件循环原子不变式）；"
            "如确需 async 化，请同步更新并发口径与本护栏",
        )


if __name__ == "__main__":
    unittest.main()
