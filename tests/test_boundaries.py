import asyncio
from typing import Annotated

import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.params import EventMessage, EventPlainText
from sqlalchemy import select

from nonebot_plugin_strategy_router import RouteContext, cancel_pending, dispatch, lifecycle
from nonebot_plugin_strategy_router.router.binding import Access
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.runtime.recovery import recover
from nonebot_plugin_strategy_router.storage import event as codec
from nonebot_plugin_strategy_router.storage import queue
from nonebot_plugin_strategy_router.storage.models import Conversation, Turn


async def test_early_reply_does_not_authorize_forget(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()

    async def send(evt, message):
        if str(evt.message) == "forget":
            started.set()
            await release.wait()

    async def handle(msg: Annotated[Message, EventMessage()]):
        pass

    bot.send.side_effect = send
    r = make(("a", handle))
    first = await r.dispatch(bot, event())
    ask = asyncio.create_task(r.dispatch(bot, event("forget"), operation="forget", send=True))
    await asyncio.wait_for(started.wait(), 4)
    async with r.store.tx() as db:
        token = (await db.scalar(select(Conversation.pending).where(Conversation.pending.is_not(None))))["token"]
    early = asyncio.create_task(r.dispatch(bot, event("yes"), operation="forget", choice=(token, "confirm")))
    async with asyncio.timeout(3):
        while sum(map(len, r.scheduler.queues.values())) < 2:
            await asyncio.sleep(0.01)
    release.set()
    assert (await ask).status == "confirm"
    assert (await early).status == "confirm"
    async with r.store.tx() as db:
        assert await db.scalar(select(Conversation.active).where(Conversation.active.is_not(None))) == first.task_id
    assert (await r.dispatch(bot, event("yes"), operation="forget", choice=(token, "confirm"))).status == "forgotten"
    assert not r.scheduler.queues


async def test_expired_file_prompt(make, event, bot):
    now = [1000.0]
    calls = []

    async def handler(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        calls.append(ctx)

    r = make(({"route_id": "files", "accepts": ["text", "file"]}, handler), clock=lambda: now[0])
    file = Message([MessageSegment("file", {"expires_at": 1002})])
    assert (await r.dispatch(bot, event(file))).status == "clarify"
    now[0] += 3
    assert (await r.dispatch(bot, event("analyze"))).status == "expired"
    assert not r.extension.calls and not calls


@pytest.mark.parametrize("persist", [True, False])
async def test_two_recovery_workers(make, event, bot, monkeypatch, persist):
    now = [1000.0]
    calls = []

    async def handler(msg: Annotated[Message, EventMessage()]):
        calls.append(msg)

    def build():
        return make(("demo", handler), clock=lambda: now[0], strategy_router_persist_events=persist)

    a, b = build(), build()
    e = event("demo")
    access = Access(bot, e, a.store)
    assert await access.authenticate()
    t = await queue.admit(a.store, access.identity, payload=codec.encode(bot, e, capture(e, bot=bot), persist))
    await queue.claim(a.store, t)
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await asyncio.gather(recover(a), recover(b))
    await asyncio.gather(*tuple(a._running_handlers), *tuple(b._running_handlers))
    async with a.store.tx() as db:
        assert (await db.get(Turn, t.id)).status == ("dispatched" if persist else "expired")
    assert len(calls) == int(persist)


async def test_host_owned_cancel_pending(make, event, bot, monkeypatch):
    async def handler(msg: Annotated[Message, EventMessage()]):
        pass

    r = make(({"route_id": "demo", "affinity": "sticky"}, handler))
    monkeypatch.setattr(lifecycle, "runtime", r)
    first = await dispatch(bot, event("demo"))
    assert first.status == "dispatched"
    assert (await cancel_pending(bot, event())).status == "idle"
    assert not bot.send.await_count and len(r.extension.calls) == 1


async def test_ambiguous_selection_reuses_original(make, event, bot):
    from nonebot_plugin_strategy_router import Extension, RouteDecision

    class Ambiguous(Extension):
        calls = 0

        async def select(self, request):
            self.calls += 1
            return RouteDecision.ambiguous(["c1", "c2"])

    seen = []

    async def handle(
        event: Event,
        msg: Annotated[Message, EventMessage()],
        text: Annotated[str, EventPlainText()],
    ):
        seen.append((event, msg, text))

    r = make(("a", handle), ("b", handle), provider=Ambiguous())
    original = event("either option")
    prompt = await r.dispatch(bot, original)
    assert prompt.status == "ambiguous" and prompt.token
    res = await r.dispatch(bot, event("1"), choice=(prompt.token, 1))
    assert res.status == "dispatched" and res.route_id == "a"
    await asyncio.gather(*tuple(r._running_handlers))
    assert seen == [(original, original.message, "either option")]
