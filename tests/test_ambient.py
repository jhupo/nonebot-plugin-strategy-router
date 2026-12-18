import asyncio
from dataclasses import replace
from typing import Annotated
from unittest.mock import AsyncMock

import pytest
from nonebot import on_message
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.matcher import matchers
from nonebot.message import handle_event
from nonebot.params import ArgPlainText
from sqlalchemy import select

from nonebot_plugin_strategy_router import ExtensionError, RouteContext, RouteDecision, RouteResult, on_route
from nonebot_plugin_strategy_router.router import selector
from nonebot_plugin_strategy_router.router.binding import Access, bind, save_group
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.router.scope import Source
from nonebot_plugin_strategy_router.runtime.recovery import recover
from nonebot_plugin_strategy_router.storage import event as codec
from nonebot_plugin_strategy_router.storage import queue
from nonebot_plugin_strategy_router.storage.models import Conversation, Outbox, Task, Turn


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
        assert not await db.scalar(select(Task)) and not await db.scalar(select(Outbox))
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
        return RouteResult("ok", "working")

    await enable(router, bot, group, mode="direct")
    downstream = on_message(priority=95, block=False)

    @downstream.handle()
    async def collect(event: Event):
        seen.append(event.get_plaintext())

    try:
        for text in ("chat", "work", "later"):
            await handle_event(bot, group(text, directed=False))
    finally:
        matchers[95].remove(downstream)
    assert seen == ["chat", "later"] and not router.extension.calls
    bot.send.assert_awaited_once()


async def test_native_wait_is_not_consumed(router, bot, group, chat):
    route = on_route("demo", "demo", affinity="sticky")
    seen = []

    @route.got("city", prompt="city?")
    async def answer(value: Annotated[str, ArgPlainText("city")]):
        seen.append(value)
        return "ok"

    await enable(router, bot, group)
    first = await router.dispatch(bot, group("start"), send=True)
    assert first.status == "need_input"
    assert (await chat("unrelated")).reason == "ambient_native_wait"
    assert not seen
    result = await router.dispatch(bot, group("Paris"), send=True)
    assert result.task_id == first.task_id and seen == ["Paris"]


@pytest.mark.parametrize("confirm", [False, True])
async def test_no_ambient_switch(router, bot, group, chat, confirm):
    router.config.strategy_router_confirm_switch = confirm
    seen = []
    route = on_route("demo", "demo", affinity="sticky")

    @route.handle()
    async def answer(ctx: RouteContext):
        seen.append(ctx.task_id)
        return RouteResult("ok", "working")

    await enable(router, bot, group)
    first = await chat("demo")
    assert (await chat("demo")).reason == "ambient_switch"
    assert (await chat("follow up")).task_id == first.task_id
    assert seen == [first.task_id, first.task_id]
    async with router.store.tx() as db:
        assert not await db.scalar(select(Conversation).where(Conversation.pending.is_not(None)))
        assert (await db.get(Task, first.task_id)).status == "active"


async def test_attachment_and_new_problem(router, bot, group, chat, monkeypatch):
    seen = []
    route = on_route("demo", "demo", accepts={"text", "image"})

    @route.handle()
    async def answer(ctx: RouteContext):
        seen.append(ctx)
        if ctx.text == "error":
            return RouteResult("upload", "need_input", missing=("image",))
        return "ok"

    await enable(router, bot, group)
    photo = MessageSegment("image", {"file": "example", "url": "https://example.org/example"})
    first = await chat("error")
    assert not (await chat("lunch")).accepted
    assert not (await chat([photo])).accepted
    router.config.strategy_router_enable_images = True
    router.extension.supports_images = True
    monkeypatch.setattr(selector, "image_fetch", AsyncMock(return_value=b"\x89PNG\r\n\x1a\nexample"))
    router.extension.select = AsyncMock(
        side_effect=[
            RouteDecision.no_match(),
            RouteDecision.matched("c1"),
            RouteDecision.matched("c2"),
            RouteDecision.matched("c1"),
        ]
    )
    assert not (await chat([photo])).accepted
    related = await chat([photo])
    new = await chat([photo, MessageSegment.text("different error")])
    other = await chat("other", user=104)
    assert first.task_id == related.task_id and first.task_id != new.task_id
    assert len({first.task_id, new.task_id, other.task_id}) == 3
    assert len(seen) == 4 and seen[1].history and not seen[2].history and not seen[3].history
    assert bot.send.await_count == 4


async def test_replay_preserves_ambient(router, bot, group, monkeypatch):
    on_route("demo", "demo")
    await enable(router, bot, group)
    router.config.strategy_router_persist_events = True
    router.extension.select = AsyncMock(return_value=RouteDecision.no_match())
    event = group("noise", directed=True)
    access = Access(bot, event, router.store)
    assert await access.authenticate()
    request = replace(capture(event, bot=bot), ambient=True)
    turn = await queue.admit(router.store, access.identity, payload=codec.encode(bot, event, request, True))
    await queue.claim(router.store, turn)
    now = router.store.now() + 35
    monkeypatch.setattr(router.store, "now", lambda: now)
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(router)
    async with router.store.tx() as db:
        assert (await db.get(Turn, turn.id)).status == "ignored"
    bot.send.assert_not_awaited()


async def test_files_prompt_and_private_feedback(router, bot, group, chat, event):
    on_route("demo", "demo", accepts={"file", "text"})
    await enable(router, bot, group)
    file = [MessageSegment("file", {"name": "report.csv"})]
    assert (await chat(file)).reason == "ambient_unverified_attachment"
    prompt = await router.dispatch(bot, group(file), automatic=True)
    assert prompt.status == "clarify"
    assert (await chat("unrelated")).reason == "ambient_pending_files"
    async with router.store.tx() as db:
        pending = await db.scalar(select(Conversation.pending).where(Conversation.pending.is_not(None)))
        assert pending["token"] == prompt.token
    private = event("private")
    private.to_me = False
    router.extension.select = AsyncMock(return_value=RouteDecision.no_match())
    assert (await router.dispatch(bot, private, automatic=True)).message


async def test_concurrent_queue_timeout_and_recovery(router, bot, group, chat, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    route = on_route("demo", "demo")

    @route.handle()
    async def work():
        started.set()
        await release.wait()
        return "ok"

    await enable(router, bot, group)
    first = asyncio.create_task(chat("work"))
    try:
        await asyncio.wait_for(started.wait(), 10)
        with monkeypatch.context() as patch:
            patch.setattr(router.config, "strategy_router_queue_timeout_seconds", 0.25)
            late = await chat("late")
        assert late.status == "timeout" and not late.accepted and not late.message
        bot.send.assert_not_awaited()
    finally:
        release.set()
        await first
    assert (await chat("demo")).status == "done"
    assert bot.send.await_count == 2


async def test_revoke_and_cancel(router, bot, group, chat):
    allowed = True

    async def permission():
        return allowed

    route = on_route("demo", "demo", permission=permission)

    @route.handle()
    async def answer():
        return RouteResult("ok", "working")

    await enable(router, bot, group)
    first = await chat("start")
    allowed = False
    denied = await chat("later")
    assert denied.reason == "ambient_denied" and not denied.accepted
    bot.send.assert_awaited_once()
    assert len(router.extension.calls) == 1
    allowed = True
    assert (await router.dispatch(bot, group(), operation="cancel")).status == "cancelled"
    second = await chat("again")
    assert second.task_id and second.task_id != first.task_id


async def test_declined_followup_does_not_stage_reroute(router, bot, group, chat):
    route = on_route("demo", "demo")

    @route.handle()
    async def answer(ctx: RouteContext):
        if ctx.text == "unrelated":
            return RouteResult(None, "out_of_scope")
        return RouteResult("ok", "working")

    await enable(router, bot, group)
    first = await chat("start")
    assert (await chat("unrelated")).reason == "ambient_out_of_scope"
    assert (await chat("continue")).task_id == first.task_id
    assert bot.send.await_count == 2


async def test_ambiguous_candidates_leave_no_prompt(router, bot, group, chat):
    route = on_route("demo", "demo")

    @route.handle()
    async def answer():
        return "ok"

    await enable(router, bot, group)
    first = await chat("start")
    router.extension.select = AsyncMock(
        side_effect=[RouteDecision.ambiguous(["c1", "c2"]), RouteDecision.matched("c1")]
    )
    result = await chat("uncertain")
    assert not result.accepted and result.reason == "ambient_ambiguous"
    assert not router.controller.prompts.saved
    assert (await chat("follow up")).task_id == first.task_id
    assert bot.send.await_count == 2


async def test_explicit_target_and_unbound_group(router, bot, group, chat):
    router.config.strategy_router_default_groups = ()
    route = on_route("demo", "demo")

    @route.handle()
    async def answer():
        return "ok"

    assert not (await chat("unbound")).accepted
    bot.send.assert_not_awaited()
    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "desk", ["demo"])
    await bind(router, src, ["desk"], trigger="mention")
    assert not (await chat("unaddressed")).accepted
    result = await router.dispatch(bot, group(directed=False), automatic=True, route_id="demo", send=True)
    assert result.message == "ok" and result.accepted and not router.extension.calls
    bot.send.assert_awaited_once()
