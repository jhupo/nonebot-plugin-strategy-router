from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteContext, RouteResult


async def test_sticky(make, event, bot):
    seen = []

    async def sales(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))
        return RouteResult("continue", "working", summary="month")

    r = make(({"route_id": "sales", "affinity": "sticky"}, sales))
    for i in range(4):
        e = event("sales" if i == 0 else "by province")
        res = await r.dispatch(bot, e, send=True)
        assert res.status == "working", (res, r.extension.calls)
        assert seen[i][0] is e.message
        assert len(seen[i][1].history) == i
    assert len({ctx.task_id for _, ctx in seen}) == 1
    assert len(r.extension.calls) == 1 and bot.send.await_count == 4


async def test_fill(make, event, bot):
    async def weather(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        return "sunny" if ctx.missing else RouteResult("which city?", "need_input", missing=("city",))

    r = make(("weather", weather))
    a = await r.dispatch(bot, event())
    b = await r.dispatch(bot, event("Hangzhou"))
    c = await r.dispatch(bot, event())
    assert a.status == "need_input" and a.task_id == b.task_id != c.task_id
    assert len(r.extension.calls) == 3


async def test_prefer_original_and_new_task(make, event, bot):
    seen = []

    async def kb(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))
        return RouteResult("ok", "working")

    r = make(({"route_id": "kb", "affinity": "prefer"}, kb), strategy_router_confirm_switch=True)
    a = await r.dispatch(bot, event("kb leave"))
    b = await r.dispatch(bot, event("what about probation"))
    assert a.task_id == b.task_id
    original = event("kb travel")
    prompt = await r.dispatch(bot, original)
    assert prompt.status == "confirm"
    c = await r.dispatch(bot, event("yes"), choice=(prompt.token, "confirm"))
    assert c.task_id != a.task_id and c.status == "working"
    assert seen[-1][0] is original.message and not seen[-1][1].history
    assert len(r.extension.calls) == 3


async def test_out_of_scope_and_resume(make, event, bot):
    seen = []

    async def kb(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        return RouteResult("ok", "out_of_scope" if ctx.history else "working")

    async def weather(message: Annotated[Message, EventMessage()]):
        seen.append(message)
        return "fine"

    r = make(({"route_id": "kb", "affinity": "sticky"}, kb), ("weather", weather))
    a = await r.dispatch(bot, event("kb leave"))
    original = event("weather Hangzhou")
    prompt = await r.dispatch(bot, original)
    assert prompt.status == "confirm"
    assert len(r.extension.calls) == 1
    assert (
        await r.dispatch(bot, event("yes"), operation="forget", choice=(prompt.token, "confirm"))
    ).status == "expired"
    assert len(r.extension.calls) == 1 and not seen
    assert (await r.dispatch(bot, event("yes"), choice=(prompt.token, "confirm"))).message == "fine"
    assert seen[0] is original.message and len(r.extension.calls) == 2
    assert (await r.dispatch(bot, event("resume"), operation="resume", argument=a.task_id[:10])).status == "resumed"
    from sqlalchemy import select

    from nonebot_plugin_strategy_router.storage.models import Conversation, Task

    async with r.store.tx() as db:
        assert await db.scalar(select(Conversation.active).where(Conversation.active.is_not(None))) == a.task_id
    prompt = await r.dispatch(bot, event("forget"), operation="forget")
    assert (
        await r.dispatch(bot, event("yes"), choice=(prompt.token, "confirm"), operation="forget")
    ).status == "forgotten"
    async with r.store.tx() as db:
        assert not await db.scalar(select(Task))


async def test_expiry_and_completion(make, event, bot):
    now = [10000]

    async def handler(message: Annotated[Message, EventMessage()]):
        return RouteResult("ok", "done" if str(message) == "done" else "working")

    r = make(({"route_id": "sales", "affinity": "sticky"}, handler), clock=lambda: now[0])
    a = await r.dispatch(bot, event())
    await r.dispatch(bot, event("done"))
    now[0] += 200
    assert (await r.dispatch(bot, event("again"))).task_id == a.task_id
    await r.dispatch(bot, event("done"))
    now[0] += 310
    b = await r.dispatch(bot, event())
    assert b.task_id != a.task_id
    now[0] += 1900
    assert (await r.dispatch(bot, event("continue"))).task_id != b.task_id
    assert len(r.extension.calls) == 4


async def test_new_is_a_local_pause_and_can_be_resumed(make, event, bot):
    async def active(message: Annotated[Message, EventMessage()]):
        return RouteResult("ok", "working")

    async def failed(message: Annotated[Message, EventMessage()]):
        return RouteResult("error", "failed")

    r = make(({"route_id": "active", "affinity": "sticky"}, active), ("failed", failed))
    a = await r.dispatch(bot, event("active"))
    assert (await r.dispatch(bot, event("failed"), route_id="failed")).status == "failed"
    assert (await r.dispatch(bot, event("continue"))).task_id == a.task_id
    assert (await r.dispatch(bot, event("pause"), operation="pause")).status == "paused"
    assert len(r.extension.calls) == 1
    assert (await r.dispatch(bot, event("failed"))).status == "failed"
    assert (await r.dispatch(bot, event("resume"), operation="resume", argument=a.task_id)).status == "resumed"
    assert (await r.dispatch(bot, event("continue"))).task_id == a.task_id
