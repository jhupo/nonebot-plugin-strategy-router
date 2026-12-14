from nonebot_plugin_strategy_router import RouteResult


async def test_direct_and_version(make, event, bot):
    async def handle(msg):
        return RouteResult("ok", "working")

    spec = {"route_id": "item", "affinity": "sticky"}
    r = make((spec, handle))
    a = await r.dispatch(bot, event(), route_id="item")
    assert a.status == "working" and not r.provider.calls
    next_router = make(({**spec, "revision": "2"}, handle))
    assert (await next_router.dispatch(bot, event())).status == "unavailable"
    assert not next_router.provider.calls
    other = await next_router.dispatch(bot, event(user=102))
    assert other.task_id != a.task_id
    assert (
        await next_router.dispatch(bot, event("/route resume " + a.task_id, user=102), command=True)
    ).status == "not_found"


async def test_no_candidate(make, event, bot):
    r = make()
    assert (await r.dispatch(bot, event())).status == "no_match"
    assert not r.provider.calls
