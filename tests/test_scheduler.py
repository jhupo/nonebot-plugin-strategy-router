import asyncio
from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteContext, RouteResult


async def test_serial_and_parallel(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()
    order = []

    async def handler(msg: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        order.append(str(msg))
        if str(msg) == "A":
            started.set()
            await release.wait()
        return RouteResult("ok", "working")

    spec = {"route_id": "sales", "affinity": "sticky"}
    r = make((spec, handler), strategy_router_session_queue_size=1)
    other = make((spec, handler), strategy_router_session_queue_size=1)
    a = asyncio.create_task(r.dispatch(bot, event("A")))
    await asyncio.wait_for(started.wait(), 3)
    b = asyncio.create_task(other.dispatch(bot, event("B")))
    async with asyncio.timeout(3):
        while not other.scheduler.queues:
            await asyncio.sleep(0.01)
    assert (await r.dispatch(bot, event("busy"))).status == "busy"
    c = await asyncio.wait_for(other.dispatch(bot, event("C", user=102)), 3)
    release.set()
    first, second = await asyncio.gather(a, b)
    assert first.task_id == second.task_id != c.task_id
    assert order == ["A", "C", "B"] and len(other.extension.calls) == 1


async def test_duplicate(make, event, bot):
    async def handler(msg: Annotated[Message, EventMessage()]):
        return "ok"

    r = make(("one", handler))
    one = event()
    results = await asyncio.gather(*(r.dispatch(bot, one, send=True) for _ in range(3)))
    assert sorted(x.status for x in results) == ["done", "duplicate", "duplicate"]
    assert bot.send.await_count == 1


async def test_waiting_turn_times_out_without_dispatch(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def handler(msg: Annotated[Message, EventMessage()]):
        seen.append(str(msg))
        started.set()
        await release.wait()
        return "ok"

    r = make(("test", handler), strategy_router_queue_timeout_seconds=0.3, strategy_router_concurrency=1)
    first = asyncio.create_task(r.dispatch(bot, event("first")))
    await asyncio.wait_for(started.wait(), 4)
    try:
        assert (await r.dispatch(bot, event("late"))).status == "timeout"
    finally:
        release.set()
        await first
    assert seen == ["first"] and not r.scheduler.queues
    assert (await r.dispatch(bot, event("fresh"))).status == "done"


async def test_per_route_deadline_sends_once(router, bot, event):
    from nonebot_plugin_strategy_router import on_route

    route = on_route("demo", "demo", timeout=0.03)

    @route.handle()
    async def slow():
        await asyncio.Event().wait()

    async with asyncio.timeout(4):
        result = await router.dispatch(bot, event(), send=True)
    assert result.status == "timeout" and result.delivery == "sent"
    bot.send.assert_awaited_once()
