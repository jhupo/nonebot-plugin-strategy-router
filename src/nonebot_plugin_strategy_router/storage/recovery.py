"""Scan expired leases and fence turn transitions before replay."""

from sqlalchemy import select

from ..runtime.log import emit
from .models import Conversation, Turn
from .store import BUFFERED, PENDING


async def scan(store):
    now = store.now()
    async with store.tx() as db:
        failed = select(Conversation.scope).where(Conversation.expires <= now)
        expired = select(Turn).where(Turn.scope.in_(failed), Turn.status.in_(PENDING)).order_by(Turn.created).limit(128)
        return list((await db.scalars(expired)).all())


async def replayable(store, turn):
    now = store.now()
    age = now - turn.created
    config = store.config
    if turn.status in BUFFERED and age < 12:
        return False
    if turn.status == "queued" and age < config.strategy_router_queue_timeout_seconds:
        return False
    async with store.tx() as db:
        conversation = await store.lock(db, turn.scope)
        current = await db.get(Turn, turn.id)
        if (
            conversation.expires > store.now()
            or not current
            or current.status != turn.status
            or conversation.epoch != turn.epoch
        ):
            return False
        if turn.status == "executing":
            current.status, current.payload = "review", None
        elif (
            not config.strategy_router_persist_events
            or not turn.payload
            or age >= store.retention
            or turn.status in ("queued", "buffered", "deferred")
            or turn.provider != store.provider_id
        ):
            current.status, current.payload = "expired", None
        else:
            if turn.status == "planned":
                current.status = turn.status = "running"
            # claim(replay=True) acquires the new lease atomically after restoration.
            return True
    emit("recovery", current.status, level="WARNING", turn_id=turn.id, previous=turn.status)
    return False


async def expire(store, turn):
    async with store.tx() as db:
        conversation = await store.lock(db, turn.scope)
        current = await db.get(Turn, turn.id)
        if (
            conversation.expires <= store.now()
            and conversation.epoch == turn.epoch
            and current
            and current.status == "running"
        ):
            current.status, current.payload = "expired", None
