import asyncio
from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router.router.binding import Access
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.runtime.recovery import recover
from nonebot_plugin_strategy_router.storage import event as codec
from nonebot_plugin_strategy_router.storage import queue
from nonebot_plugin_strategy_router.storage.models import Turn


async def test_legacy_executing_turn_moves_to_review_without_replay(make, event, bot, monkeypatch):
    now = [1000.0]
    calls = []

    async def handler(msg: Annotated[Message, EventMessage()]):
        calls.append(msg)

    r = make(("demo", handler), clock=lambda: now[0], strategy_router_persist_events=True)
    e = event("demo")
    access = Access(bot, e, r.store)
    assert await access.authenticate()
    turn = await queue.admit(r.store, access.identity, payload=codec.encode(bot, e, capture(e, bot=bot), True))
    claim = await queue.claim(r.store, turn)
    await r.store.verify(claim, route="demo")
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    async with r.store.tx() as db:
        row = await db.get(Turn, turn.id)
        assert row.status == "review" and row.payload is None
    assert not calls


async def test_dispatched_turn_is_never_replayed(make, event, bot, monkeypatch):
    now = [1000.0]
    calls = []

    async def handler(msg: Annotated[Message, EventMessage()]):
        calls.append(msg)

    r = make(("demo", handler), clock=lambda: now[0], strategy_router_persist_events=True)
    res = await r.dispatch(bot, event("demo"), send=True)
    await asyncio.gather(*tuple(r._running_handlers))
    assert res.status == "dispatched" and len(calls) == 1
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    assert len(calls) == 1
