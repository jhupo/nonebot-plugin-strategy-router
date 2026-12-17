from typing import Annotated
from unittest.mock import AsyncMock

from nonebot.adapters import Message
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11.permission import PRIVATE
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteResult


async def test_private_and_groups(make, event, bot):
    bot.get_group_info = AsyncMock(return_value={})
    bot.get_group_member_info = AsyncMock(return_value={"role": "member"})

    async def handler(message: Annotated[Message, EventMessage()]):
        return RouteResult("ok", "working")

    r = make(
        ({"route_id": "secret", "affinity": "sticky", "permission": PRIVATE}, handler),
        ({"route_id": "other", "affinity": "sticky"}, handler),
    )
    d = event("secret").model_dump()
    d.update(message_type="group", sub_type="normal", sender={"nickname": "bob", "role": "member"})
    a = await r.dispatch(bot, GroupMessageEvent(group_id=11, **d))
    b = await r.dispatch(bot, GroupMessageEvent(group_id=12, **d))
    c = await r.dispatch(bot, event("secret"))
    assert a.route_id == b.route_id == "other" and c.route_id == "secret"
    assert len({a.task_id, b.task_id, c.task_id}) == 3
    assert len(r.extension.calls[0][1]) == 1
