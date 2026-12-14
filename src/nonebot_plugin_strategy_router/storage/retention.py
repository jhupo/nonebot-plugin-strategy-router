from sqlalchemy import delete, select, update

from .models import Conversation, History, Outbox, Task, Turn
from .store import PENDING


async def cleanup(store):
    cutoff = store.now() - store.retention
    async with store.tx() as db:
        for cls in (History, Outbox, Turn):
            statement = delete(cls).where(cls.created <= cutoff)
            if cls is Turn:
                statement = statement.where(Turn.status.not_in(PENDING))
            await db.execute(statement)
        await db.execute(
            update(Conversation)
            .where(Conversation.active.in_(select(Task.id).where(Task.updated <= cutoff)))
            .values(active=None, pending=None)
        )
        await db.execute(delete(Task).where(Task.updated <= cutoff))
        await db.execute(
            update(Conversation)
            .where(
                Conversation.pending.is_not(None),
                Conversation.pending["expires"].as_float() <= store.now(),
                Conversation.expires <= store.now(),
            )
            # Strip all retained content but reject a late confirmation once, rather
            # than letting an isolated "yes" start a new business operation.
            .values(pending={"expired": True, "token": "expired"})
        )
