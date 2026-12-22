import asyncio
from typing import Annotated

import pytest
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.onebot.v11 import MessageSegment, PrivateMessageEvent
from nonebot.matcher import Matcher, current_event, current_matcher, matchers
from nonebot.message import handle_event
from nonebot.params import Depends, EventMessage, EventPlainText
from nonebot.typing import T_State

from nonebot_plugin_strategy_router import RouteContext, on_route


@pytest.fixture
def routed(router):
    demo = on_route("demo", "demo", accepts={"text", "file"})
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
    original = event([MessageSegment.text("  demo\n"), MessageSegment("file", {"name": "a", "file_id": "test"})])
    await handle_event(bot, original)
    await asyncio.gather(*tuple(router._running_handlers))
    assert len(seen) == 4 and seen[0] == "open" and seen[3] == "close"
    sender, incoming, local, state = seen[1]
    message, cached, text, ctx, shared = seen[2]
    assert sender is bot and incoming is original and isinstance(local, demo)
    assert message is cached is original.message and state is shared
    assert text == original.get_plaintext() and ctx.text == "demo"
    assert ctx.attachments[0].segment is message[1]
    assert bot.send.await_args.kwargs["message"] == "Received 2 segments"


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
    assert [r.status for r in results] == ["dispatched", "dispatched"]
    await asyncio.gather(*tuple(router._running_handlers))
    assert sorted(call.kwargs["message"] for call in bot.send.await_args_list) == ["first", "second"]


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
    assert result.status == "dispatched"
    await asyncio.gather(*tuple(router._running_handlers))
    assert not called and bot.send.await_args.kwargs["message"] == "stop"
