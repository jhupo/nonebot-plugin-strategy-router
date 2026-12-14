import asyncio
from typing import Annotated

import pytest
from fakes import RulesProvider
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.onebot.v11 import MessageSegment, PrivateMessageEvent
from nonebot.matcher import Matcher, current_event, current_matcher, matchers
from nonebot.message import handle_event
from nonebot.params import Depends, EventMessage, EventPlainText
from nonebot.typing import T_State
from uniperm import grant_subject, revoke_subject

from nonebot_plugin_strategy_router import (
    Config,
    RouteContext,
    RouteResult,
    lifecycle,
    matcher,
    on_route,
)
from nonebot_plugin_strategy_router.matcher import RouteRegistry
from nonebot_plugin_strategy_router.router import Router
from nonebot_plugin_strategy_router.storage import TaskStore


@pytest.fixture
def routed(monkeypatch):
    registry = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", registry)
    demo = on_route("demo", "demo", permission_node="router.use", accepts={"text", "file"})
    config = Config(strategy_router_enabled=True, strategy_router_provider="fakes")
    router = Router(config, registry, RulesProvider(), TaskStore(config))
    monkeypatch.setattr(lifecycle, "runtime", router)
    return demo, router


async def test_native_handler_chain(routed, bot, event):
    demo, router = routed
    seen = []
    assert issubclass(demo, Matcher)
    assert not any(demo in group for group in matchers.values())

    async def resource(event: Event):
        seen.append("open")
        yield event.get_message()
        seen.append("close")

    @demo.handle(parameterless=[Depends(resource)])
    async def first(bot: Bot, event: PrivateMessageEvent, matcher: Matcher, state: T_State):
        seen.append((bot, event, matcher, state))
        state["count"] = len(event.get_message())

    @demo.handle()
    async def second(
        state: T_State,
        ctx: RouteContext,
        message: Annotated[Message, EventMessage()],
        text: Annotated[str, EventPlainText()],
        cached: Annotated[Message, Depends(resource)],
    ):
        seen.append((message, cached, text, ctx, state))
        await demo.finish(f"Received {state['count']} segments")

    @demo.handle()
    async def unreachable():
        seen.append("unexpected")

    router.registry.freeze()
    with pytest.raises(RuntimeError):
        demo.handle()(unreachable)
    original = event(
        [MessageSegment.text("  demo\n"), MessageSegment("file", {"name": "a", "file_id": "test"})]
    )
    await handle_event(bot, original)
    assert len(seen) == 4 and seen[0] == "open" and seen[3] == "close"
    sender, incoming, local, state = seen[1]
    message, cached, text, ctx, shared = seen[2]
    assert sender is bot and incoming is original and isinstance(local, demo)
    assert message is cached is original.message and state is shared
    assert text == original.get_plaintext() and ctx.text == "demo"
    assert ctx.attachments[0].segment is message[1]
    bot.send.assert_awaited_once_with(original, "Received 2 segments")


async def test_host_owns_deferred_reply(routed, bot, event):
    demo, router = routed

    @demo.handle()
    async def handle(matcher: Matcher, event: Event):
        if event.get_plaintext() == "silent":
            return
        if event.get_plaintext() == "segment":
            await matcher.finish(MessageSegment.text("one"))
        await demo.send(event.get_message())
        await demo.finish()

    router.registry.freeze()
    original = event("demo")
    result = await router.dispatch(bot, original)
    assert result.status == "done" and result.message is original.message
    silent = await router.dispatch(bot, event("silent"), send=True)
    assert silent.status == "done" and silent.message is None
    assert str((await router.dispatch(bot, event("segment"))).message) == "one"
    bot.send.assert_not_awaited()


async def test_isolated_matchers(routed, bot, event):
    demo, router = routed
    barrier = asyncio.Barrier(2)

    @demo.handle()
    async def handle(event: Event, state: T_State, matcher: Matcher):
        state["value"] = event.get_plaintext()
        await asyncio.wait_for(barrier.wait(), 3)
        assert current_event.get() is event and current_matcher.get() is matcher
        await demo.finish(state["value"])

    router.registry.freeze()
    results = await asyncio.gather(
        router.dispatch(bot, event("first", user=101)),
        router.dispatch(bot, event("second", user=102)),
    )
    assert [r.message for r in results] == ["first", "second"]
    bot.send.assert_not_awaited()


async def test_cancel_discards_staged_reply(routed, bot, event):
    demo, router = routed
    started = asyncio.Event()

    @demo.handle()
    async def handle():
        await demo.send("stale")
        started.set()
        await asyncio.Event().wait()

    router.registry.freeze()
    pending = asyncio.create_task(router.dispatch(bot, event(), send=True))
    await asyncio.wait_for(started.wait(), 3)
    await router.dispatch(bot, event("/route cancel"), command=True)
    assert (await pending).status == "cancelled"
    bot.send.assert_not_awaited()


async def test_revocation_discards_finish(routed, bot, event):
    demo, router = routed
    await grant_subject("default", "router.use")

    @demo.handle()
    async def handle():
        await revoke_subject("default", "router.use")
        await demo.finish("private result")

    router.registry.freeze()
    result = await router.dispatch(bot, event(user=103), send=True)
    assert result.status == "denied"
    assert bot.send.await_count == 1 and bot.send.await_args.args[1] != "private result"


async def test_finish_inside_dependency(routed, bot, event):
    demo, router = routed
    called = []

    async def stop():
        await demo.finish("stop")

    @demo.handle()
    async def handle(value: Annotated[str, Depends(stop)]):
        called.append(value)

    router.registry.freeze()
    result = await router.dispatch(bot, event())
    assert not called and result.status == "done" and result.message == "stop"
    bot.send.assert_not_awaited()


async def test_typed_legacy_result_stops_chain(routed, bot, event):
    demo, router = routed

    @demo.handle()
    async def handle(message: Message, *, ctx: RouteContext):
        assert message is original.message
        return RouteResult(ctx.text, "need_input", missing=("city",))

    @demo.handle()
    async def unreachable():
        raise AssertionError

    router.registry.freeze()
    original = event("  demo  ")
    result = await router.dispatch(bot, original)
    assert result.status == "need_input" and result.message == "demo"


async def test_duplicate_replies_are_not_sent(routed, bot, event):
    demo, router = routed

    @demo.handle()
    async def handle():
        await demo.send("first")
        await demo.finish("second")

    router.registry.freeze()
    result = await router.dispatch(bot, event())
    assert result.status == "failed"
    bot.send.assert_not_awaited()
