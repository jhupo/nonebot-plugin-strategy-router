"""Scoped task and history queries. Presentation belongs to the services layer."""

from sqlalchemy import select

from .models import Conversation, History, Outbox, Task, Turn


async def delivery_issues(store, scope):
    """Report recovery failures without exposing task names or message content."""
    async with store.tx() as db:
        cutoff = store.now() - store.retention
        blocked = await db.scalar(
            select(Outbox.turn_id)
            .where(Outbox.scope == scope, Outbox.status == "unknown", Outbox.created > cutoff)
            .limit(1)
        )
        unsent = await db.scalar(
            select(Outbox.turn_id)
            .where(Outbox.scope == scope, Outbox.status == "undeliverable", Outbox.created > cutoff)
            .limit(1)
        )
        interrupted = await db.scalar(
            select(Turn.status)
            .where(
                Turn.scope == scope,
                Turn.status.in_(("review", "expired")),
                Turn.created > cutoff,
            )
            .order_by(Turn.seq.desc())
            .limit(1)
        )
    return blocked, bool(unsent), interrupted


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


async def interrupted(store, claim, routes):
    """Only recent tasks interrupted by a successful switch in this generation."""
    if not routes:
        return []
    cutoff = store.now() - min(store.retention, store.config.strategy_router_bind_ttl_seconds)
    async with store.tx() as db:
        barrier = (
            await db.scalar(
                select(Turn.seq)
                .where(Turn.scope == claim.scope, Turn.status == "ready")
                .order_by(Turn.seq.desc())
                .limit(1)
            )
            or 0
        )
        q = (
            select(Task)
            .where(
                Task.scope == claim.scope,
                Task.status == "suspended",
                Task.updated > cutoff,
                Task.route.in_(routes),
                Task.affinity != "none",
            )
            .order_by(Task.updated.desc(), Task.id)
            .limit(32)
        )
        return [
            t
            for t in await db.scalars(q)
            if (
                t.details.get("seq", 0) > barrier
                and t.details.get("epoch") == claim.turn.epoch
                and t.details.get("provider") == store.provider_id
                and t.details.get("context_scope") == "task"
                and t.revision == routes[t.route]
            )
        ][:3]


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
