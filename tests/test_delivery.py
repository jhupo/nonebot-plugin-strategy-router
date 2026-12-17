from typing import Annotated
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters import Message
from nonebot.params import EventMessage
from sqlalchemy import select

from nonebot_plugin_strategy_router import DispatchResult, RouteContext
from nonebot_plugin_strategy_router.router.binding import Access
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.runtime.delivery import NotDelivered
from nonebot_plugin_strategy_router.runtime.recovery import recover
from nonebot_plugin_strategy_router.storage import event as codec
from nonebot_plugin_strategy_router.storage import outbox, queue, recovery
from nonebot_plugin_strategy_router.storage.models import Outbox, Turn


async def test_receipt_unknown(make, event, bot):
    calls = []

    async def handle(msg: Annotated[Message, EventMessage()]):
        calls.append(msg)
        return "ok"

    r = make(("r", handle))
    bot.send.side_effect = TimeoutError
    e = event()
    await r.dispatch(bot, e, send=True)
    assert (await r.dispatch(bot, e, send=True)).status == "duplicate"
    await r.dispatch(bot, event(), send=True)
    assert len(calls) == 2 and bot.send.await_count == 1
    async with r.store.tx() as db:
        assert list(await db.scalars(select(Outbox.status).order_by(Outbox.seq))) == [
            "unknown",
            "pending",
        ]


async def test_known_unsent(make, event, bot):
    async def handle(msg: Annotated[Message, EventMessage()]):
        return "ok"

    r = make(("r", handle))
    bot.send = AsyncMock(side_effect=[NotDelivered(), {"message_id": 1}])
    await r.dispatch(bot, event(), send=True)
    assert bot.send.await_count == 2 and len(r.extension.calls) == 1


async def _pending(r, bot, e, route=None):
    access = Access(bot, e, r.store)
    assert await access.authenticate()
    turn = await queue.admit(r.store, access.identity)
    claim = await queue.claim(r.store, turn)
    await r.store.commit(
        claim,
        DispatchResult("done", "done", route),
        deliver=True,
        target=codec.encode(bot, e, capture(e, bot=bot), True),
    )
    await queue.finish(r.store, turn, claim)
    return turn.id


async def test_recover_after_commit(make, event, bot, monkeypatch):
    r = make(strategy_router_persist_events=True)
    e = event()
    await _pending(r, bot, e)
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    await recover(r)
    assert bot.send.await_count == 1 and not r.extension.calls


async def test_recover_lease(make, event, bot, monkeypatch):
    now = [1000.0]
    seen = []

    async def handle(message: Annotated[Message, EventMessage()]):
        seen.append(message)
        return "done"

    r = make(("demo", handle), clock=lambda: now[0], strategy_router_persist_events=True)
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    for executing in (False, True):
        e = event("demo")
        access = Access(bot, e, r.store)
        assert await access.authenticate()
        turn = await queue.admit(r.store, access.identity, payload=codec.encode(bot, e, capture(e, bot=bot), True))
        claim = await queue.claim(r.store, turn)
        if executing:
            await r.store.verify(claim, route="demo")
        now[0] += 35
        await recover(r)
        async with r.store.tx() as db:
            assert (await db.get(Turn, turn.id)).status == ("review" if executing else "done")
        assert len(seen) == 1


async def test_gateway_change_expires_interrupted_turn(make, bot, event, monkeypatch):
    now = [1000.0]

    async def handler(msg: Annotated[Message, EventMessage()]):
        raise AssertionError

    def build(host):
        return make(
            ("demo", handler),
            clock=lambda: now[0],
            strategy_router_persist_events=True,
            strategy_router_extension="@openai",
            strategy_router_model="example",
            strategy_router_key="test-only",
            strategy_router_baseurl=f"https://{host}.example/v1",
        )

    a, b = build("a"), build("b")
    e = event()
    access = Access(bot, e, a.store)
    assert await access.authenticate()
    turn = await queue.admit(a.store, access.identity, payload=codec.encode(bot, e, capture(e, bot=bot), True))
    await queue.claim(a.store, turn)
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(b)
    async with b.store.tx() as db:
        assert (await db.get(Turn, turn.id)).status == "expired"
    assert not b.extension.calls and not bot.send.await_count


async def test_gateway_change_rejects_pending_file(make, bot, event):
    from nonebot.adapters.onebot.v11 import Message, MessageSegment

    async def handler(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        raise AssertionError

    def build(host):
        return make(
            ({"route_id": "demo", "accepts": ["file", "text"]}, handler),
            strategy_router_persist_events=True,
            strategy_router_extension="@openai",
            strategy_router_model="example",
            strategy_router_key="test-only",
            strategy_router_baseurl=f"https://{host}.example/v1",
        )

    a, b = build("old"), build("new")
    upload = event(Message([MessageSegment("file", {"name": "sample"})]))
    assert (await a.dispatch(bot, upload, send=True)).status == "clarify"
    assert (await b.dispatch(bot, event("summarize"))).status == "expired"
    assert not b.extension.calls


async def test_disconnected_reply_expires_and_unblocks_successor(make, event, bot, monkeypatch):
    now = [1000.0]
    r = make(strategy_router_persist_events=True, clock=lambda: now[0])
    first = await _pending(r, bot, event())
    monkeypatch.setattr(codec, "get_bots", lambda: {})
    await recover(r)
    async with r.store.tx() as db:
        assert (await db.get(Outbox, first)).status == "pending"
    now[0] += r.config.strategy_router_turn_timeout_seconds + r.store.lease
    await recover(r)
    async with r.store.tx() as db:
        item = await db.get(Outbox, first)
        assert item.status == "undeliverable" and item.target is item.text is None
    await _pending(r, bot, event())
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    assert bot.send.await_count == 1


@pytest.mark.parametrize("reason", ["missing", "revoked", "identity"])
async def test_unsafe_reply_is_retired(make, event, bot, monkeypatch, reason):
    async def handler(message: Annotated[Message, EventMessage()]):
        return "ok"

    r = make(("demo", handler), strategy_router_persist_events=True)
    key = await _pending(r, bot, event(), "removed" if reason == "missing" else "demo")
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    if reason == "revoked":
        monkeypatch.setattr(Access, "permits", AsyncMock(return_value=False))
    elif reason == "identity":
        r.config.strategy_router_tenant = "other"
    await recover(r)
    async with r.store.tx() as db:
        item = await db.get(Outbox, key)
        assert item.status == "undeliverable" and item.target is item.text is None
    assert not bot.send.await_count


async def test_unknown_receipt_blocks_only_its_scope(make, event, bot):
    now = [1000.0]
    r = make(strategy_router_persist_events=True, clock=lambda: now[0])
    key = await _pending(r, bot, event())
    assert await outbox.take_reply(r.store, key)
    await outbox.discard_pending(r.store, key)
    await _pending(r, bot, event())
    other = await _pending(r, bot, event(user=102))
    now[0] += r.store.lease + 1
    _, replies = await recovery.scan(r.store)
    assert [row.turn_id for row, _ in replies] == [other]
    async with r.store.tx() as db:
        item = await db.get(Outbox, key)
        assert item.status == "unknown" and item.target is item.text is None


async def test_one_failed_check_does_not_abort_batch(make, event, bot, monkeypatch):
    r = make(strategy_router_persist_events=True)
    await _pending(r, bot, event())
    await _pending(r, bot, event(user=102))
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    original = Access.authenticate

    async def authenticate(self):
        if self.event.user_id == 101:
            raise TimeoutError
        return await original(self)

    monkeypatch.setattr(Access, "authenticate", authenticate)
    await recover(r)
    assert bot.send.await_count == 1 and bot.send.await_args.args[0].user_id == 102
