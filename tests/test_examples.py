import asyncio
import runpy
from pathlib import Path
from unittest.mock import AsyncMock

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.matcher import matchers
from nonebot.message import handle_event
from nonebot.rule import TrieRule

from nonebot_plugin_strategy_router import Config, lifecycle, matcher
from nonebot_plugin_strategy_router.extension import load_extension
from nonebot_plugin_strategy_router.matcher import RouteRegistry
from nonebot_plugin_strategy_router.router import Router
from nonebot_plugin_strategy_router.storage import TaskStore


async def test_offline_examples(bot, event, monkeypatch):
    examples = Path(__file__).resolve().parents[1] / "examples"
    monkeypatch.syspath_prepend(str(examples))
    monkeypatch.setattr(TrieRule, "prefix", type(TrieRule.prefix)())
    registry = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", registry)
    config = Config(
        strategy_router_enabled=True, strategy_router_default_groups=("suite",), strategy_router_extension="local_rules"
    )
    provider = load_extension(config.strategy_router_extension)
    provider.select = AsyncMock(wraps=provider.select)
    runtime = Router(registry, provider, TaskStore(config))
    monkeypatch.setattr(lifecycle, "runtime", runtime)
    previous = set(matchers[1])
    try:
        runpy.run_path(str(examples / "route_demo.py"))
        registry.freeze()
        original = event("echo hello  ")
        await handle_event(bot, original)
        await asyncio.gather(*tuple(runtime._running_handlers))
        assert bot.send.await_args.kwargs["message"] is original.message
        await handle_event(bot, event("report"))
        await asyncio.gather(*tuple(runtime._running_handlers))
        assert bot.send.await_args.kwargs["message"] == "Please upload a file."
        await handle_event(bot, event("/demo_echo hello"))
        assert str(bot.send.await_args.kwargs["message"]) == "hello"
        upload = Message([MessageSegment("file", {"name": "report.csv"}), MessageSegment.text("report")])
        await handle_event(bot, event(upload))
        await asyncio.gather(*tuple(runtime._running_handlers))
        assert bot.send.await_args.kwargs["message"] == "Files received: 1. Send end to finish."
        await handle_event(bot, event("end"))
        await asyncio.gather(*tuple(runtime._running_handlers))
        assert bot.send.await_args.kwargs["message"] == "Report complete."
        assert bot.send.await_count == 5
        assert provider.select.await_count == 2
    finally:
        for command in set(matchers[1]) - previous:
            command.destroy()
        await runtime.aclose()
