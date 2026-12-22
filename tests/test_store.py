from typing import Annotated

import pytest
from nonebot.adapters import Message
from nonebot.params import EventMessage
from sqlalchemy import select

from nonebot_plugin_strategy_router import DispatchResult
from nonebot_plugin_strategy_router.errors import StaleTurn
from nonebot_plugin_strategy_router.router.scope import Identity
from nonebot_plugin_strategy_router.storage import queue
from nonebot_plugin_strategy_router.storage.models import Conversation, History, Outbox, Task, Turn
from nonebot_plugin_strategy_router.storage.retention import cleanup


async def test_fence(make):
    now = [10.0]
    store = make(clock=lambda: now[0]).store
    turn = await queue.admit(store, Identity("conv", "id", True))
    claim = await queue.claim(store, turn)
    assert claim.token
    now[0] += 31
    with pytest.raises(StaleTurn):
        await store.commit(claim, DispatchResult("dispatched"))
    await queue.finish(store, turn, claim)


async def test_retention(make, event, bot):
    now = [1000000.0]

    async def fn(message: Annotated[Message, EventMessage()]):
        pass

    r = make(("demo", fn), clock=lambda: now[0])
    await r.dispatch(bot, event())
    now[0] += 8 * 86400
    await cleanup(r.store)
    async with r.store.tx() as db:
        for model in (History, Turn, Task):
            assert not await db.scalar(select(model))


async def test_cleanup_respects_lease_and_cleans_legacy_outbox(make):
    now = [100000.0]
    store = make(clock=lambda: now[0], strategy_router_retention_days=1, strategy_router_persist_events=True).store
    cutoff = now[0] - store.retention
    async with store.tx() as db:
        db.add_all(
            [
                Conversation(scope="a", active="old", lease="worker", expires=now[0] + 30),
                Task(
                    id="old",
                    scope="a",
                    route="r",
                    revision="1",
                    affinity="prefer",
                    status="completed",
                    updated=cutoff,
                    details={},
                ),
                Conversation(scope="b"),
                Turn(id="b", scope="b", seq=1, epoch=0, status="dispatched", created=cutoff, route="r"),
                Outbox(
                    turn_id="b",
                    scope="b",
                    seq=1,
                    epoch=0,
                    status="pending",
                    created=cutoff,
                    text="legacy",
                    target={"x": 1},
                ),
            ]
        )
    await cleanup(store)
    async with store.tx() as db:
        assert await db.get(Task, "old") and (await db.get(Conversation, "a")).active == "old"
        assert not await db.get(Turn, "b") and not await db.get(Outbox, "b")
    now[0] += 31
    await cleanup(store)
    async with store.tx() as db:
        c = await db.get(Conversation, "a")
        assert c.version == 1 and c.active is None and not await db.get(Task, "old")
