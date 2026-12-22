"""Scoped routing history queries. Presentation belongs to the caller."""

from sqlalchemy import select

from .models import Conversation, History, Task, Turn
from .store import PENDING


async def has_work(store, scope, operation):
    """Keep cancellation and erasure available after access is restricted."""
    async with store.tx() as db:
        session = await db.get(Conversation, scope)
        if not session:
            return False
        if session.pending and not session.pending.get("expired"):
            return True
        if operation == "forget":
            if session.active:
                return True
            return await db.scalar(
                select(
                    select(Task.id).where(Task.scope == scope).exists()
                    | select(History.scope).where(History.scope == scope).exists()
                )
            )
        if operation == "cancel":
            return bool(
                await db.scalar(select(Turn.id).where(Turn.scope == scope, Turn.status.in_(PENDING)).limit(1))
            )
        return False


async def history(store, task, *, limit=20, outbound=False):
    async with store.tx() as db:
        q = (
            select(History.content)
            .where(
                History.task_id == task.id,
                History.scope == task.scope,
                History.created > store.now() - store.retention,
            )
            .order_by(History.seq.desc())
            .limit(limit)
        )
        turns = reversed((await db.scalars(q)).all())
        return tuple(
            {k: v for k, v in turn.items() if k != "share_with"}
            for turn in turns
            if not outbound or turn.get("share_with") == store.provider_id
        )


async def scene_window(store, key):
    async with store.tx() as db:
        epoch = await db.scalar(select(Conversation.epoch).where(Conversation.scope == key))
        rows = await db.scalars(
            select(History.content)
            .where(History.scope == key, History.created > store.now() - store.retention)
            .order_by(History.seq.desc())
            .limit(10)
        )
        return epoch, tuple(reversed(rows.all()))
