"""Scan expired leases and fence turn transitions before replay."""

from sqlalchemy import select, update

from ..runtime.log import emit
from .models import Conversation, Outbox, Turn
from .outbox import has_earlier_reply
from .store import PENDING


async def scan(store):
    now = store.now()
    persist = store.config.strategy_router_persist_events
    async with store.tx() as db:
        failed = select(Conversation.scope).where(Conversation.expires <= now)
        await db.execute(
            update(Outbox)
            .where(
                Outbox.scope.in_(failed),
                Outbox.status == "sending",
                Outbox.created < now - store.lease,
            )
            .values(status="unknown", text=None, target=None)
        )
        await db.execute(
            update(Outbox)
            .where(
                Outbox.scope.in_(failed),
                Outbox.status == "pending",
                Outbox.created < now - store.lease,
                (Outbox.target.is_(None) | Outbox.text.is_(None)) if persist else True,
            )
            .values(status="undeliverable", text=None, target=None)
        )
        expired = select(Turn).where(Turn.scope.in_(failed), Turn.status.in_(PENDING)).order_by(Turn.created).limit(128)
        turns = list((await db.scalars(expired)).all())
        pending = (
            select(Outbox, Turn.route)
            .join(Turn, Turn.id == Outbox.turn_id)
            .where(
                Outbox.status == "pending",
                Outbox.scope.in_(failed),
                ~has_earlier_reply(Outbox.scope, Outbox.seq),
            )
            .order_by(Outbox.created)
            .limit(128)
        )
        return turns, (await db.execute(pending)).all()


async def replayable(store, turn):
    now = store.now()
    age = now - turn.created
    config = store.config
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
            or turn.status == "queued"
            or turn.provider != store.provider_id
        ):
            current.status, current.payload = "expired", None
        else:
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
