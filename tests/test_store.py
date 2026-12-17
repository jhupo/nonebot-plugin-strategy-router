from typing import Annotated

import pytest
from nonebot.adapters import Message
from nonebot.params import EventMessage
from sqlalchemy import select

from nonebot_plugin_strategy_router import DispatchResult
from nonebot_plugin_strategy_router.errors import StaleTurn
from nonebot_plugin_strategy_router.router.scope import Identity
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
        await store.commit(claim, DispatchResult("done"))
    await queue.finish(store, turn, claim)


async def test_retention(make, event, bot):
    now = [1000000.0]

    async def fn(message: Annotated[Message, EventMessage()]):
        return "ok"

    r = make(("demo", fn), clock=lambda: now[0])
    await r.dispatch(bot, event())
    now[0] += 8 * 86400
    await cleanup(r.store)
    async with r.store.tx() as db:
        for model in (History, Turn, Task):
            assert not await db.scalar(select(model))


async def test_cleanup_respects_lease_and_outbox(make):
    from nonebot_plugin_strategy_router.storage.models import Conversation, Outbox
    from nonebot_plugin_strategy_router.storage.recovery import scan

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
                    status="active",
                    updated=cutoff,
                    details={},
                ),
                Conversation(scope="b"),
                Turn(id="b", scope="b", seq=1, epoch=0, status="done", created=cutoff, route="r"),
                Outbox(
                    turn_id="b",
                    scope="b",
                    seq=1,
                    epoch=0,
                    status="pending",
                    created=cutoff + 1,
                    text="reply",
                    target={"x": 1},
                ),
            ]
        )
    await cleanup(store)
    async with store.tx() as db:
        assert await db.get(Task, "old") and (await db.get(Conversation, "a")).active == "old"
    assert [item.turn_id for item, _ in (await scan(store))[1]] == ["b"]
    now[0] += 31
    await cleanup(store)
    async with store.tx() as db:
        c = await db.get(Conversation, "a")
        assert c.version == 1 and c.active is None and not await db.get(Task, "old")
        assert not await db.get(Turn, "b") and not await db.get(Outbox, "b")


async def test_resume_filters_before_limit(make):
    from nonebot_plugin_strategy_router.storage.tasks import suspended

    store = make().store
    now = store.now()
    async with store.tx() as db:
        db.add_all(
            [
                Task(
                    id=str(i),
                    scope="a",
                    route="r",
                    revision="0" if i else "1",
                    affinity="prefer",
                    status="suspended",
                    updated=now - 33 + i,
                    details=dict(epoch=0, seq=1, provider=store.provider_id, context_scope="task"),
                )
                for i in range(33)
            ]
        )
    assert [
        row.id
        async for row in suspended(
            store, "a", routes={"r": "1"}, epoch=0, cutoff=now - 60, fingerprint=store.provider_id
        )
    ] == ["0"]
