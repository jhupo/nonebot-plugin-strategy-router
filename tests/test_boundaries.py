import asyncio
from typing import Annotated

import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.params import EventMessage, EventPlainText
from pydantic import BaseModel
from sqlalchemy import select

from nonebot_plugin_strategy_router import RouteContext, RouteResult
from nonebot_plugin_strategy_router.errors import Rejected
from nonebot_plugin_strategy_router.router.binding import Access
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.runtime.recovery import recover
from nonebot_plugin_strategy_router.storage import event as codec
from nonebot_plugin_strategy_router.storage import outbox, queue
from nonebot_plugin_strategy_router.storage.models import Conversation, Outbox, Turn
from nonebot_plugin_strategy_router.storage.retention import cleanup


@pytest.mark.parametrize("affinity", ["prefer", "sticky"])
@pytest.mark.parametrize("expired", [True, False])
async def test_declined_or_expired_never_switches(make, event, bot, affinity, expired):
    now = [1000.0]
    calls = []

    async def kb(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        calls.append(ctx.task_id)
        return RouteResult("ok", "out_of_scope" if str(msg) == "other" else "working")

    async def other(msg: Annotated[Message, EventMessage()]):
        pytest.fail("A declined operation must not run")

    r = make(
        ({"route_id": "kb", "affinity": affinity}, kb),
        ("other", other),
        clock=lambda: now[0],
        strategy_router_confirm_switch=True,
    )
    first = await r.dispatch(bot, event("kb"))
    prompt = await r.dispatch(bot, event("other"))
    assert prompt.status == "confirm"
    before = len(r.extension.calls)
    if expired:
        now[0] += 301
        await cleanup(r.store)
        async with r.store.tx() as db:
            pending = await db.scalar(select(Conversation.pending).where(Conversation.pending.is_not(None)))
            assert pending == {"expired": True, "token": "expired"}
        assert (await r.dispatch(bot, event("yes"), choice=(prompt.token, "confirm"))).status == "expired"
    else:
        assert (await r.dispatch(bot, event("no"), choice=(prompt.token, "reject"))).status == "declined"
    assert len(r.extension.calls) == before
    assert (await r.dispatch(bot, event("continue"))).task_id == first.task_id
    assert set(calls) == {first.task_id}


async def test_early_reply_does_not_authorize_forget(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()

    async def send(evt, message):
        if str(evt.message) == "forget":
            started.set()
            await release.wait()

    async def handle(msg: Annotated[Message, EventMessage()]):
        return "ok"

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
    assert (await ask).delivery == "sent"
    assert (await early).status == "confirm"
    async with r.store.tx() as db:
        assert await db.scalar(select(Conversation.active).where(Conversation.active.is_not(None))) == first.task_id
    assert (await r.dispatch(bot, event("yes"), operation="forget", choice=(token, "confirm"))).status == "forgotten"
    assert not r.scheduler.queues


async def test_expired_file_and_waiting_input(make, event, bot):
    now = [1000.0]
    calls = []

    async def handler(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        calls.append(ctx)
        if not ctx.attachments:
            return RouteResult("upload a file", "need_input", missing=("file",))
        return "ok"

    r = make(({"route_id": "files", "accepts": ["text", "file"]}, handler), clock=lambda: now[0])
    file = Message([MessageSegment("file", {"expires_at": 1002})])
    assert (await r.dispatch(bot, event(file))).status == "clarify"
    now[0] += 3
    assert (await r.dispatch(bot, event("analyze"))).status == "expired"
    assert not r.extension.calls
    first = await r.dispatch(bot, event("analyze"))
    assert (await r.dispatch(bot, event("continue"))).status == "need_input"
    assert (await r.dispatch(bot, event(file))).status == "expired"
    final = await r.dispatch(bot, event(Message([MessageSegment("file", {})])))
    assert final.task_id == first.task_id and final.status == "done"
    assert len(calls) == 2 and len(r.extension.calls) == 2


async def test_user_schema_and_literal_command(make, event, bot):
    class Query(BaseModel):
        text: str

    async def handle(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        query = Query.model_validate({"text": ctx.text})
        assert query.text == str(msg)
        return RouteResult(query.text)

    r = make(("schema", handle))
    res = await r.dispatch(bot, event("cancel"))
    assert res.message == "cancel"
    assert r.extension.calls[0][0].text == "cancel"


async def test_handler_cannot_raise_control_command(make, event, bot):
    async def handle(msg: Annotated[Message, EventMessage()]):
        raise Rejected("cancelled", "private error text")

    r = make(("test", handle))
    result = await r.dispatch(bot, event())
    assert result.status == "failed" and "private" not in result.message


async def test_receipt_review(make, event, bot):
    async def handle(msg: Annotated[Message, EventMessage()]):
        return "done"

    r = make(("test", handle))
    bot.send.side_effect = TimeoutError
    result = await r.dispatch(bot, event(), send=True)
    assert result.delivery == "unknown"
    async with r.store.tx() as db:
        assert (await db.get(Outbox, result.turn_id)).status == "unknown"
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

    async def handler(msg: Annotated[Message, EventMessage()]):
        calls.append(msg)
        await asyncio.sleep(0.03)
        return "ok"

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
    async with a.store.tx() as db:
        assert (await db.get(Turn, t.id)).status == ("done" if persist else "expired")
    assert len(calls) == bot.send.await_count == int(persist)


async def test_host_owned_control_command(make, event, bot, monkeypatch):
    from nonebot_plugin_strategy_router import cancel_task, dispatch, lifecycle

    async def handler(msg: Annotated[Message, EventMessage()]):
        return RouteResult("ok", "working")

    r = make(({"route_id": "demo", "affinity": "sticky"}, handler))
    monkeypatch.setattr(lifecycle, "runtime", r)
    first = await dispatch(bot, event("demo"))
    assert first.status == "working"
    assert (await cancel_task(bot, event())).status == "cancelled"
    assert (await cancel_task(bot, event())).status == "idle"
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
        return "ok"

    r = make(("a", handle), ("b", handle), provider=Ambiguous())
    original = event("either option")
    prompt = await r.dispatch(bot, original)
    assert prompt.status == "ambiguous"
    assert (await r.dispatch(bot, event("3"), choice=(prompt.token, 3))).status == "confirm"
    assert (await r.dispatch(bot, event("2"), choice=(prompt.token, 2))).route_id == "b"
    assert r.extension.calls == len(seen) == 1
    incoming, message, text = seen[0]
    assert incoming is original and message is original.message and text == "either option"


async def test_recovery_respects_disabled_persistence(make, event, bot, monkeypatch):
    now = [1000.0]
    r = make(clock=lambda: now[0])
    e = event("demo")
    access = Access(bot, e, r.store)
    assert await access.authenticate()
    t = await queue.admit(r.store, access.identity, payload=codec.encode(bot, e, capture(e, bot=bot), True))
    await queue.claim(r.store, t)
    now[0] += 35
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(r)
    async with r.store.tx() as db:
        row = await db.get(Turn, t.id)
        assert row.status == "expired" and row.payload is None
    assert not bot.send.await_count
