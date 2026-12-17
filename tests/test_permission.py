from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage
from uniperm import grant_subject, require_perm, revoke_subject

from nonebot_plugin_strategy_router import RouteResult


async def test_uniperm_revocation(make, event, bot):
    calls = []

    async def handler(message: Annotated[Message, EventMessage()]):
        calls.append(message)
        return RouteResult("ok", "working")

    r = make(
        (
            {
                "route_id": "sales",
                "affinity": "sticky",
                "permission": require_perm("sales.read"),
            },
            handler,
        )
    )
    assert not await r.list_routes(bot, event(user=103))
    assert (await r.dispatch(bot, event(user=103))).status == "no_match"
    assert not r.extension.calls
    assert (await r.dispatch(bot, event(user=103), route_id="sales")).status == "denied"
    await grant_subject("default", "sales.read")
    assert (await r.dispatch(bot, event(user=103))).status == "working"
    await revoke_subject("default", "sales.read")
    assert (await r.dispatch(bot, event(user=103))).status == "denied"
    assert len(calls) == len(r.extension.calls) == 1
    assert not await r.list_routes(bot, event(user=103))
