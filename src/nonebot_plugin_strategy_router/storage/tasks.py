"""Scoped task and history queries. Presentation belongs to the caller."""

from sqlalchemy import func, select, tuple_

from .models import Conversation, History, Outbox, Task, Turn
from .store import PENDING


async def has_work(store, scope, operation):
    """Keep cancellation and erasure available after access is restricted."""
    async with store.tx() as db:
        session = await db.get(Conversation, scope)
        if not session:
            return False
        if session.active or (session.pending and not session.pending.get("expired")):
            return True
        if operation == "forget":
            return await db.scalar(
                select(
                    select(Task.id).where(Task.scope == scope).exists()
                    | select(History.scope).where(History.scope == scope).exists()
                    | select(Outbox.turn_id).where(Outbox.scope == scope).exists()
                )
            )
        if operation == "cancel":
            return await db.scalar(
                select(
                    select(Turn.id).where(Turn.scope == scope, Turn.status.in_(PENDING)).exists()
                    | select(Outbox.turn_id).where(Outbox.scope == scope, Outbox.status == "pending").exists()
                )
            )
        return False


async def list_tasks(store, scope, *, active=False):
    async with store.tx() as db:
        q = select(Task).where(
            Task.scope == scope,
            Task.status != "cancelled",
            Task.updated > store.now() - store.retention,
        )
        if active:
            q = q.join(Conversation, Conversation.active == Task.id).where(Conversation.scope == scope)
        return list((await db.scalars(q.order_by(Task.updated.desc()))).all())


async def suspended(store, scope, *, routes, epoch, cutoff, fingerprint):
    """Apply all eligibility constraints before limiting the result set."""
    barrier = (
        select(func.coalesce(func.max(Turn.seq), 0))
        .where(Turn.scope == scope, Turn.status == "paused")
        .scalar_subquery()
    )
    q = (
        select(Task)
        .where(
            Task.scope == scope,
            Task.status == "suspended",
            Task.updated > cutoff,
            tuple_(Task.route, Task.revision).in_(list(routes.items())),
            Task.affinity != "none",
            Task.details["seq"].as_integer() > barrier,
            Task.details["epoch"].as_integer() == epoch,
            Task.details["provider"].as_string() == fingerprint,
            Task.details["context_scope"].as_string() == "task",
        )
        .order_by(Task.updated.desc(), Task.id)
    )
    offset = 0
    while True:
        async with store.tx() as db:
            rows = (await db.scalars(q.offset(offset).limit(16))).all()
        if not rows:
            break
        for row in rows:
            yield row
        offset += len(rows)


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
