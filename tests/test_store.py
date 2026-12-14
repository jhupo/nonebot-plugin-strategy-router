import pytest
from sqlalchemy import select

from nonebot_plugin_strategy_router import TurnResult
from nonebot_plugin_strategy_router.errors import StaleTurn
from nonebot_plugin_strategy_router.events.identity import Identity
from nonebot_plugin_strategy_router.storage import queue
from nonebot_plugin_strategy_router.storage.models import History, Task, Turn
from nonebot_plugin_strategy_router.storage.retention import cleanup


async def test_fence(make):
    now = [10.0]
    store = make(clock=lambda: now[0]).store
    turn = await queue.admit(store, Identity("conv", "id", True))
    claim = await queue.claim(store, turn)
    assert claim.token
    now[0] += 31
    with pytest.raises(StaleTurn):
        await store.commit(claim, TurnResult("done"))
    await queue.finish(store, turn, claim)


async def test_retention(make, event, bot):
    now = [1000000.0]

    async def fn(message):
        return "ok"

    r = make(("demo", fn), clock=lambda: now[0])
    await r.dispatch(bot, event())
    now[0] += 8 * 86400
    await cleanup(r.store)
    async with r.store.tx() as db:
        for model in (History, Turn, Task):
            assert not await db.scalar(select(model))
