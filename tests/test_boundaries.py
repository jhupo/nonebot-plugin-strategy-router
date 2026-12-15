import asyncio
from typing import Annotated

import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.params import EventMessage, EventPlainText
from pydantic import BaseModel
from sqlalchemy import select

from nonebot_plugin_strategy_router import RouteResult
from nonebot_plugin_strategy_router.errors import Rejected
from nonebot_plugin_strategy_router.events import persistence as codec
from nonebot_plugin_strategy_router.events.messages import capture
from nonebot_plugin_strategy_router.events.permission import Access
from nonebot_plugin_strategy_router.services.recovery import recover
from nonebot_plugin_strategy_router.storage import outbox, queue
from nonebot_plugin_strategy_router.storage.models import Conversation, Outbox, Turn
from nonebot_plugin_strategy_router.storage.retention import cleanup


@pytest.mark.parametrize("affinity", ["prefer", "sticky"])
@pytest.mark.parametrize("expired", [True, False])
async def test_declined_or_expired_never_switches(make, event, bot, affinity, expired):
    now = [1000.0]
    calls = []

    async def kb(msg, *, ctx):
        calls.append(ctx.task_id)
        return RouteResult("ok", "out_of_scope" if str(msg) == "other" else "working")

    async def other(msg):
        pytest.fail("A declined operation must not run")

    r = make(
        ({"route_id": "kb", "affinity": affinity}, kb),
        ("other", other),
        clock=lambda: now[0],
        strategy_router_confirm_switch=True,
    )
    first = await r.dispatch(bot, event("kb"))
    assert (await r.dispatch(bot, event("other"))).status == "confirm"
    before = len(r.provider.calls)
    if expired:
        now[0] += 301
        await cleanup(r.store)
        async with r.store.tx() as db:
            pending = await db.scalar(select(Conversation.pending))
            assert pending == {"expired": True, "token": "expired"}
        assert (await r.dispatch(bot, event("yes"))).status == "expired"
    else:
        assert (await r.dispatch(bot, event("no"))).status == "declined"
    assert len(r.provider.calls) == before
    assert (await r.dispatch(bot, event("continue"))).task_id == first.task_id
    assert set(calls) == {first.task_id}


async def test_early_reply_does_not_authorize_forget(make, event, bot):
    started, release, admitted = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def send(evt, message):
        if str(evt.message) == "/route forget":
            started.set()
            await release.wait()

    async def handle(msg):
        return "ok"

    bot.send.side_effect = send
    r = make(("a", handle))
    first = await r.dispatch(bot, event())
    ask = asyncio.create_task(r.dispatch(bot, event("/route forget"), command=True, send=True))
    await asyncio.wait_for(started.wait(), 4)
    early = asyncio.create_task(r.dispatch(bot, event("yes"), accepted=admitted.set))
    await asyncio.wait_for(admitted.wait(), 4)
    release.set()
    assert (await ask).delivery == "sent"
    assert (await early).status == "confirm"
    assert first.task_id[:10] in (await r.dispatch(bot, event("/route tasks"), command=True)).message
    assert (await r.dispatch(bot, event("yes"))).status == "forgotten"
    assert not r.scheduler.queues


async def test_expired_file_and_waiting_input(make, event, bot):
    now = [1000.0]
    calls = []

    async def handler(msg, *, ctx):
        calls.append(ctx)
        if not ctx.attachments:
            return RouteResult("upload a file", "need_input", missing=("file",))
        return "ok"

    r = make(({"route_id": "files", "accepts": ["text", "file"]}, handler), clock=lambda: now[0])
    file = Message([MessageSegment("file", {"expires_at": 1002})])
    assert (await r.dispatch(bot, event(file))).status == "clarify"
    now[0] += 3
    assert (await r.dispatch(bot, event("analyze"))).status == "expired"
    assert not r.provider.calls
    first = await r.dispatch(bot, event("analyze"))
    assert (await r.dispatch(bot, event("continue"))).status == "need_input"
    assert (await r.dispatch(bot, event(file))).status == "expired"
    final = await r.dispatch(bot, event(Message([MessageSegment("file", {})])))
    assert final.task_id == first.task_id and final.status == "done"
    assert len(calls) == 2 and len(r.provider.calls) == 2


async def test_user_schema_and_literal_command(make, event, bot):
    class Query(BaseModel):
        text: str

    async def handle(msg, *, ctx):
        query = ctx.validate_input({"text": ctx.text})
        return RouteResult(str(msg), data=query)

    r = make(({"route_id": "schema", "input_schema": Query, "result_schema": Query}, handle))
    res = await r.dispatch(bot, event("cancel"))
    assert res.message == "cancel" and res.data.text == "cancel"
    assert r.provider.calls[0][0].text == "cancel"


async def test_handler_cannot_raise_control_command(make, event, bot):
    async def handle(msg):
        raise Rejected("cancelled", "private error text")

    r = make(("test", handle))
    result = await r.dispatch(bot, event())
    assert result.status == "failed" and "private" not in result.message


async def test_receipt_review(make, event, bot):
    async def handle(msg):
        return "done"

    r = make(("test", handle))
    bot.send.side_effect = TimeoutError
    result = await r.dispatch(bot, event(), send=True)
    assert result.delivery == "unknown"
    assert result.turn_id[:12] in (await r.dispatch(bot, event("/route status"), command=True)).message
    assert await outbox.reconcile(r.store, result.turn_id, delivered=True)
    assert not await outbox.reconcile(r.store, result.turn_id, delivered=False)
    async with r.store.tx() as db:
        item = await db.get(Outbox, result.turn_id)
        assert item.status == "sent" and item.text is item.target is None
    assert bot.send.await_count == 1


@pytest.mark.parametrize("persist", [True, False])
async def test_two_recovery_workers(make, event, bot, monkeypatch, persist):
    now = [1000.0]
    calls = []

    async def handler(msg):
        calls.append(msg)
        await asyncio.sleep(0.03)
        return "ok"

    def build():
        return make(("demo", handler), clock=lambda: now[0], strategy_router_persist_events=persist)

    a, b = build(), build()
    e = event("demo")
    access = Access(bot, e, "default")
    assert await access.authenticate()
    t = await queue.admit(a.store, access.identity, payload=codec.encode(bot, e, capture(e), persist))
    await queue.claim(a.store, t)
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await asyncio.gather(recover(a), recover(b))
    async with a.store.tx() as db:
        assert (await db.get(Turn, t.id)).status == ("done" if persist else "expired")
    assert len(calls) == bot.send.await_count == int(persist)
    if not persist:
        assert "resend" in (await a.dispatch(bot, event("/route status"), command=True)).message


async def test_host_owned_control_command(make, event, bot, monkeypatch):
    from nonebot_plugin_strategy_router import dispatch, lifecycle

    async def handler(msg):
        return RouteResult("ok", "working")

    r = make(({"route_id": "demo", "affinity": "sticky"}, handler))
    monkeypatch.setattr(lifecycle, "runtime", r)
    first = await dispatch(bot, event("demo"))
    assert first.status == "working"
    assert (await dispatch(bot, event("/route cancel"), command=True)).status == "cancelled"
    assert (await dispatch(bot, event("/route cancel"), command=True)).status == "idle"
    assert not bot.send.await_count and len(r.provider.calls) == 1


async def test_ambiguous_selection_reuses_original(make, event, bot):
    from nonebot_plugin_strategy_router import Provider, RouteDecision

    class Ambiguous(Provider):
        calls = 0

        async def decide(self, *, state, options):
            self.calls += 1
            return RouteDecision.ambiguous()

    seen = []

    async def handle(
        event: Event,
        msg: Annotated[Message, EventMessage()],
        text: Annotated[str, EventPlainText()],
    ):
        seen.append((event, msg, text))
        return "ok"

    r = make(("a", handle), ("b", handle), provider=Ambiguous())
    original = event("either option")
    assert (await r.dispatch(bot, original)).status == "ambiguous"
    assert (await r.dispatch(bot, event("3"))).status == "confirm"
    assert (await r.dispatch(bot, event("2"))).route_id == "b"
    assert r.provider.calls == len(seen) == 1
    incoming, message, text = seen[0]
    assert incoming is original and message is original.message and text == "either option"


async def test_recovery_respects_disabled_persistence(make, event, bot, monkeypatch):
    now = [1000.0]
    r = make(clock=lambda: now[0])
    e = event("demo")
    access = Access(bot, e, "default")
    assert await access.authenticate()
    t = await queue.admit(r.store, access.identity, payload=codec.encode(bot, e, capture(e), True))
    await queue.claim(r.store, t)
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    async with r.store.tx() as db:
        row = await db.get(Turn, t.id)
        assert row.status == "expired" and row.payload is None
    assert not bot.send.await_count
