from sqlalchemy import delete, select

from .models import Conversation, History, Outbox, Task, Turn
from .store import PENDING


async def cleanup(store):
    now = store.now()
    cutoff = now - store.retention
    # Lock only scopes with expired data. Re-evaluate under the same lock as claim().
    stale = (
        select(Task.scope)
        .where(Task.updated <= cutoff)
        .union(
            select(History.scope).where(History.created <= cutoff),
            select(Outbox.scope).where(Outbox.created <= cutoff),
            select(Turn.scope).where(Turn.created <= cutoff, Turn.status.not_in(PENDING)),
            select(Conversation.scope).where(Conversation.pending["expires"].as_float() <= now),
        )
    )
    async with store.tx() as db:
        scopes = (await db.scalars(stale)).all()
    for scope in scopes:
        async with store.tx() as db:
            c = await store.lock(db, scope)
            if c.expires > store.now():
                continue
            for model in (History, Outbox):
                await db.execute(delete(model).where(model.scope == scope, model.created <= cutoff))
            await db.execute(
                delete(Turn).where(
                    Turn.scope == scope,
                    Turn.created <= cutoff,
                    Turn.status.not_in(PENDING),
                    ~select(Outbox.turn_id).where(Outbox.turn_id == Turn.id).exists(),
                )
            )
            expired = await db.scalars(select(Task.id).where(Task.scope == scope, Task.updated <= cutoff))
            if c.active in set(expired):
                c.active = c.pending = None
                c.version += 1
            elif c.pending and c.pending.get("expires", float("inf")) <= now:
                c.pending = {"expired": True, "token": "expired"}
                c.version += 1
            await db.execute(delete(Task).where(Task.scope == scope, Task.updated <= cutoff))
