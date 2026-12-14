from nonebot_plugin_strategy_router import RouteResult


async def test_sticky(make, event, bot):
    seen = []

    async def sales(message, *, ctx):
        seen.append((message, ctx))
        return RouteResult("continue", "working", summary="month")

    r = make(({"route_id": "sales", "affinity": "sticky"}, sales))
    for i in range(4):
        e = event("sales" if i == 0 else "by province")
        res = await r.dispatch(bot, e, send=True)
        assert res.status == "working", (res, r.metrics.counts)
        assert seen[i][0] is e.message
        assert len(seen[i][1].history) == i
    assert len({ctx.task_id for _, ctx in seen}) == 1
    assert len(r.provider.calls) == 1 and bot.send.await_count == 4


async def test_fill(make, event, bot):
    async def weather(message, *, ctx):
        return (
            "sunny" if ctx.missing else RouteResult("which city?", "need_input", missing=("city",))
        )

    r = make(("weather", weather))
    a = await r.dispatch(bot, event())
    b = await r.dispatch(bot, event("Hangzhou"))
    c = await r.dispatch(bot, event())
    assert a.status == "need_input" and a.task_id == b.task_id != c.task_id
    assert len(r.provider.calls) == 2


async def test_prefer_original_and_new_task(make, event, bot):
    seen = []

    async def kb(message, *, ctx):
        seen.append((message, ctx))
        return RouteResult("ok", "working")

    r = make(({"route_id": "kb", "affinity": "prefer"}, kb))
    a = await r.dispatch(bot, event("kb leave"))
    b = await r.dispatch(bot, event("what about probation"))
    assert a.task_id == b.task_id
    original = event("kb travel")
    assert (await r.dispatch(bot, original)).status == "confirm"
    c = await r.dispatch(bot, event("yes"))
    assert c.task_id != a.task_id and c.status == "working"
    assert seen[-1][0] is original.message and not seen[-1][1].history
    assert len(r.provider.calls) == 3


async def test_out_of_scope_and_resume(make, event, bot):
    seen = []

    async def kb(message, *, ctx):
        return RouteResult("ok", "out_of_scope" if ctx.history else "working")

    async def weather(message):
        seen.append(message)
        return "fine"

    r = make(({"route_id": "kb", "affinity": "sticky"}, kb), ("weather", weather))
    a = await r.dispatch(bot, event("kb leave"))
    original = event("weather Hangzhou")
    assert (await r.dispatch(bot, original)).status == "confirm"
    assert len(r.provider.calls) == 1
    assert (await r.dispatch(bot, event("/route forget yes"), command=True)).status == "invalid"
    assert len(r.provider.calls) == 1 and not seen
    assert (await r.dispatch(bot, event("yes"))).message == "fine"
    assert seen[0] is original.message and len(r.provider.calls) == 2
    assert (
        await r.dispatch(bot, event("/route resume " + a.task_id[:10]), command=True)
    ).status == "resumed"
    assert (await r.dispatch(bot, event("/route status"), command=True)).message.startswith(
        a.task_id[:10]
    )
    await r.dispatch(bot, event("/route forget"), command=True)
    assert (await r.dispatch(bot, event("yes"))).status == "forgotten"
    assert (
        await r.dispatch(bot, event("/route tasks"), command=True)
    ).message == "No tasks are available."


async def test_expiry_and_completion(make, event, bot):
    now = [10000]

    async def handler(message):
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
    assert (await r.dispatch(bot, event("continue"))).status == "suspended"
    assert len(r.provider.calls) == 3


async def test_new_is_a_local_pause_and_can_be_resumed(make, event, bot):
    async def active(message):
        return RouteResult("ok", "working")

    async def failed(message):
        return RouteResult("error", "failed")

    r = make(({"route_id": "active", "affinity": "sticky"}, active), ("failed", failed))
    a = await r.dispatch(bot, event("active"))
    assert (await r.dispatch(bot, event("/route new failed"), command=True)).status == "invalid"
    assert (await r.dispatch(bot, event("continue"))).task_id == a.task_id
    assert (await r.dispatch(bot, event("/route new"), command=True)).status == "ready"
    assert len(r.provider.calls) == 1
    assert (await r.dispatch(bot, event("failed"))).status == "failed"
    assert (
        await r.dispatch(bot, event("/route resume " + a.task_id), command=True)
    ).status == "resumed"
    assert (await r.dispatch(bot, event("continue"))).task_id == a.task_id
