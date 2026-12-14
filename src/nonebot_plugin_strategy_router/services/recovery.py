"""Restart recovery. Never retry a business call with an unknown outcome."""

import asyncio

from ..events.permission import Access
from ..events.persistence import restore
from ..storage import outbox, recovery
from ..storage.retention import cleanup
from .delivery import deliver


def _reconnect_expired(store, created):
    return store.now() - created >= store.config.strategy_router_turn_timeout_seconds + store.lease


async def _recover_turn(router, turn):
    store = router.store
    if not await recovery.replayable(store, turn):
        return
    restored = restore(turn.payload)
    if not restored:
        if _reconnect_expired(store, turn.created):
            await recovery.expire(store, turn)
        return
    bot, event = restored
    result = await router.dispatch(
        bot, event, send=True, replay=turn, event_id=turn.payload.get("event_id")
    )
    if result.status in ("denied", "ignored", "invalid", "unavailable"):
        await recovery.expire(store, turn)


async def _recover_reply(router, item, route):
    store = router.store
    if not router.config.strategy_router_persist_events or not item.target or item.text is None:
        # The storage scan retires non-replayable replies after the lease window.
        return
    if item.created <= store.now() - store.retention:
        return
    restored = restore(item.target)
    if not restored:
        if _reconnect_expired(store, item.created):
            await outbox.discard_pending(store, item.turn_id)
        return
    bot, event = restored
    access = Access(bot, event, router.config.strategy_router_tenant)
    if not await access.authenticate() or access.identity.scope != item.scope:
        await outbox.discard_pending(store, item.turn_id)
        return
    if route:
        binding = router.registry.get(route)
        if not binding or not await access.recheck() or not await access.permits(binding.spec):
            await outbox.discard_pending(store, item.turn_id)
            return

    async def sender(message):
        return await bot.send(event, message)

    await deliver(store, item.turn_id, sender, item.text)


async def recover(router):
    turns, items = await recovery.scan(router.store)
    for turn in turns:
        try:
            await _recover_turn(router, turn)
        except Exception as exc:
            router.metrics.record("recovery", type(exc).__name__)
    for item, route in items:
        try:
            async with asyncio.timeout(router.config.strategy_router_turn_timeout_seconds):
                await _recover_reply(router, item, route)
        except Exception as exc:
            router.metrics.record("recovery", type(exc).__name__)


async def maintain(router):
    while True:
        try:
            router.controller.prompts.expire()
            await cleanup(router.store)
            await recover(router)
        except Exception as exc:
            router.metrics.record("recovery", type(exc).__name__)
        await asyncio.sleep(30)
