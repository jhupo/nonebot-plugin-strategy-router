import asyncio
from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage
from sqlalchemy import select

from nonebot_plugin_strategy_router import RouteContext
from nonebot_plugin_strategy_router.storage.models import Task


async def test_sticky_followup(make, event, bot):
    seen = []

    async def sales(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))

    r = make(({"route_id": "sales", "affinity": "sticky"}, sales))
    for i in range(4):
        e = event("sales" if i == 0 else "by province")
        res = await r.dispatch(bot, e, send=True)
        await asyncio.gather(*tuple(r._running_handlers))
        assert res.status == "dispatched"
        assert seen[i][0] is e.message
        assert len(seen[i][1].history) == i
    assert len({ctx.task_id for _, ctx in seen}) == 1
    assert len(r.extension.calls) == 1


async def test_prefer_and_forget_history(make, event, bot):
    seen = []

    async def kb(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))

    r = make(({"route_id": "kb", "affinity": "prefer"}, kb))
    a = await r.dispatch(bot, event("kb leave"))
    await asyncio.gather(*tuple(r._running_handlers))
    b = await r.dispatch(bot, event("what about probation"))
    await asyncio.gather(*tuple(r._running_handlers))
    assert a.task_id == b.task_id
    c = await r.dispatch(bot, event("kb travel"))
    await asyncio.gather(*tuple(r._running_handlers))
    assert c.task_id != a.task_id
    assert len(r.extension.calls) == 3

    prompt = await r.dispatch(bot, event("forget"), operation="forget")
    assert prompt.status == "confirm"
    assert (
        await r.dispatch(bot, event("yes"), choice=(prompt.token, "confirm"), operation="forget")
    ).status == "forgotten"
    async with r.store.tx() as db:
        assert not await db.scalar(select(Task))


async def test_followup_expiry(make, event, bot):
    now = [10000]

    async def handler(message: Annotated[Message, EventMessage()]):
        pass

    r = make(({"route_id": "sales", "affinity": "sticky"}, handler), clock=lambda: now[0])
    a = await r.dispatch(bot, event("sales"))
    now[0] += 200
    assert (await r.dispatch(bot, event("again"))).task_id == a.task_id
    now[0] += 310
    b = await r.dispatch(bot, event("sales"))
    assert b.task_id != a.task_id
    assert len(r.extension.calls) == 2
