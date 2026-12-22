import asyncio
from unittest.mock import AsyncMock

import pytest
from nonebot import on_message
from nonebot.adapters import Event
from nonebot.matcher import matchers
from nonebot.message import handle_event
from sqlalchemy import select

from nonebot_plugin_strategy_router import ExtensionError, RouteDecision, on_route
from nonebot_plugin_strategy_router.router.binding import bind, save_group
from nonebot_plugin_strategy_router.router.scope import Source
from nonebot_plugin_strategy_router.storage.models import Conversation, Task, Turn


async def enable(router, bot, group, *, mode="auto"):
    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "desk", ["demo"], mode=mode)
    await bind(router, src, ["desk"], trigger="all")


@pytest.fixture
def chat(router, bot, group):
    async def dispatch(text, **kwargs):
        return await router.dispatch(bot, group(text, directed=False, **kwargs), automatic=True, send=True)

    return dispatch


@pytest.mark.parametrize(
    "decision, status, reason",
    [
        (RouteDecision.no_match(), "ignored", "ambient_no_match"),
        (RouteDecision.ambiguous([]), "ignored", "ambient_ambiguous"),
        (ExtensionError("offline"), "extension_error", None),
    ],
)
async def test_silent_turn(router, bot, group, chat, decision, status, reason):
    on_route("demo", "demo")
    await enable(router, bot, group)
    router.extension.select = AsyncMock(side_effect=[decision, decision])
    result = await chat("chat", mid=2345)
    assert result.status == status and not result.accepted and result.message is None
    assert result.reason == reason
    duplicate = await chat("chat", mid=2345)
    assert duplicate.status == "duplicate" and not duplicate.accepted
    router.extension.select.assert_awaited_once()
    bot.send.assert_not_awaited()
    async with router.store.tx() as db:
        assert (await db.get(Turn, result.turn_id)).status == status
        assert not await db.scalar(select(Task))
        assert not await db.scalar(select(Conversation).where(Conversation.pending.is_not(None)))
    directed = await router.dispatch(bot, group("chat"), automatic=True, send=True)
    assert directed.accepted and directed.message
    bot.send.assert_awaited_once()


async def test_propagation_and_direct_rule(router, bot, group):
    seen = []

    async def matches(event: Event):
        return event.get_plaintext() == "work"

    route = on_route("demo", "demo", rule=matches)

    @route.handle()
    async def answer():
        await route.finish("ok")

    await enable(router, bot, group, mode="direct")
    downstream = on_message(priority=95, block=False)

    @downstream.handle()
    async def collect(event: Event):
        seen.append(event.get_plaintext())

    try:
        for text in ("chat", "work", "later"):
            await handle_event(bot, group(text, directed=False))
        await asyncio.gather(*tuple(router._running_handlers))
    finally:
        matchers[95].remove(downstream)
    assert seen == ["chat", "later"] and not router.extension.calls
    bot.send.assert_awaited_once()
