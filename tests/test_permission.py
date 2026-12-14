from uniperm import grant_subject, revoke_subject

from nonebot_plugin_strategy_router import RouteResult


async def test_uniperm_revocation(make, event, bot):
    calls = []

    async def handler(message):
        calls.append(message)
        return RouteResult("ok", "working")

    r = make(
        ({"route_id": "sales", "affinity": "sticky", "permission_node": "sales.read"}, handler)
    )
    assert (await r.dispatch(bot, event(user=103))).status == "denied"
    await grant_subject("default", "router.use")
    assert (await r.dispatch(bot, event(user=103))).status == "no_match"
    assert not r.provider.calls
    assert (await r.dispatch(bot, event(user=103), route_id="sales")).status == "denied"
    await grant_subject("default", "sales.read")
    assert (await r.dispatch(bot, event(user=103))).status == "working"
    await revoke_subject("default", "sales.read")
    assert (await r.dispatch(bot, event(user=103))).status == "denied"
    assert len(calls) == len(r.provider.calls) == 1
    assert not await r.list_routes(bot, event(user=103))
