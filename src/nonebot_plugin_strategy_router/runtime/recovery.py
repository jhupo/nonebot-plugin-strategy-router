"""Restart recovery for pending routing turns. Dispatched handlers are never replayed."""

import asyncio

from ..storage import recovery
from ..storage.event import restore
from ..storage.retention import cleanup
from .log import emit


def _reconnect_expired(store, created):
    return store.now() - created >= store.config.strategy_router_turn_timeout_seconds + store.lease


async def _recover_turn(router, turn):
    store = router.store
    if not await recovery.replayable(store, turn):
        return
    if turn.batch_id:
        from ..router.batch.recovery import replay

        await replay(router, turn)
        return
    restored = restore(turn.payload)
    if not restored:
        if _reconnect_expired(store, turn.created):
            await recovery.expire(store, turn)
            emit("recovery", "reconnect_timeout", turn_id=turn.id, level="WARNING")
        return
    bot, event = restored
    result = await router.dispatch(bot, event, send=True, replay=turn, event_id=turn.payload.get("event_id"))
    emit("recovery", "replayed", turn_id=turn.id, status=result.status)
    if result.status in ("denied", "ignored", "invalid", "unavailable"):
        await recovery.expire(store, turn)


async def recover(router):
    turns = await recovery.scan(router.store)
    if turns:
        emit("recovery", "scan", level="DEBUG", turns=len(turns))
    for turn in turns:
        try:
            await _recover_turn(router, turn)
        except Exception as exc:
            emit("recovery", "failed", level="ERROR", turn_id=turn.id, error=type(exc).__name__)


async def maintain(router):
    while True:
        try:
            router.controller.prompts.expire()
            await cleanup(router.store)
            await recover(router)
        except Exception as exc:
            emit("recovery", "failed", level="ERROR", turn_id=None, error=type(exc).__name__)
        await asyncio.sleep(30)
