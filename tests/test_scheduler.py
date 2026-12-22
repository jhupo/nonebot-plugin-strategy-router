import asyncio
from typing import Annotated

from fakes import RulesExtension
from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteDecision


async def test_control_plane_serial_and_parallel(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()
    order = []

    class SlowSelect(RulesExtension):
        async def select(self, request):
            if request.state.text == "A":
                started.set()
                await release.wait()
            return RouteDecision.matched("c1")

    async def handler(msg: Annotated[Message, EventMessage()]):
        order.append(str(msg))

    spec = {"route_id": "sales", "affinity": "sticky"}
    provider = SlowSelect()
    r = make((spec, handler), provider=provider, strategy_router_session_queue_size=1)
    other = make((spec, handler), provider=provider, strategy_router_session_queue_size=1)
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
    await asyncio.gather(*tuple(r._running_handlers), *tuple(other._running_handlers))
    assert first.status == second.status == c.status == "dispatched"
    assert first.task_id == second.task_id != c.task_id
    assert set(order) == {"A", "B", "C"}


async def test_duplicate(make, event, bot):
    seen = []

    async def handler(msg: Annotated[Message, EventMessage()]):
        seen.append(str(msg))

    r = make(("one", handler))
    one = event()
    results = await asyncio.gather(*(r.dispatch(bot, one, send=True) for _ in range(3)))
    await asyncio.gather(*tuple(r._running_handlers))
    assert sorted(x.status for x in results) == ["dispatched", "duplicate", "duplicate"]
    assert len(seen) == 1


async def test_waiting_turn_times_out_during_slow_selection(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()
    seen = []

    class SlowSelect(RulesExtension):
        async def select(self, request):
            if request.state.text == "first":
                started.set()
                await release.wait()
            return RouteDecision.matched("c1")

    async def handler(msg: Annotated[Message, EventMessage()]):
        seen.append(str(msg))

    r = make(
        ("test", handler),
        provider=SlowSelect(),
        strategy_router_queue_timeout_seconds=0.3,
        strategy_router_concurrency=1,
    )
    first = asyncio.create_task(r.dispatch(bot, event("first")))
    await asyncio.wait_for(started.wait(), 4)
    try:
        assert (await r.dispatch(bot, event("late"))).status == "timeout"
    finally:
        release.set()
        await first
    await asyncio.gather(*tuple(r._running_handlers))
    assert seen == ["first"] and not r.scheduler.queues
    assert (await r.dispatch(bot, event("fresh"))).status == "dispatched"
