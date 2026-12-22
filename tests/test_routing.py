from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage


async def test_direct_and_version(make, event, bot):
    async def handle(msg: Annotated[Message, EventMessage()]):
        pass

    spec = {"route_id": "item", "affinity": "sticky"}
    r = make((spec, handle))
    a = await r.dispatch(bot, event(), route_id="item")
    assert a.status == "dispatched" and not r.extension.calls
    next_router = make(({**spec, "version": "2"}, handle))
    assert (await next_router.dispatch(bot, event())).status == "unavailable"
    assert not next_router.extension.calls
    other = await next_router.dispatch(bot, event(user=102))
    assert other.status == "dispatched" and other.task_id != a.task_id


async def test_no_candidate(make, event, bot):
    r = make()
    assert (await r.dispatch(bot, event())).status == "no_match"
    assert not r.extension.calls
