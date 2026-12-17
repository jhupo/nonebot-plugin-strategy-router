"""Ordered reply claims and receipt transitions, without network I/O."""

from sqlalchemy import select, update
from sqlalchemy.orm import aliased

from ..errors import StaleTurn
from .models import Conversation, Outbox, Task


def has_earlier_reply(scope, seq):
    earlier = aliased(Outbox)
    return (
        select(earlier.turn_id)
        .where(
            earlier.scope == scope,
            earlier.seq < seq,
            earlier.status.in_(("pending", "sending", "unknown")),
        )
        .exists()
    )


async def discard_pending(store, turn_id):
    """A concurrent sender or cancellation wins over stale recovery work."""
    async with store.tx() as db:
        await db.execute(
            update(Outbox)
            .where(Outbox.turn_id == turn_id, Outbox.status == "pending")
            .values(status="undeliverable", text=None, target=None)
        )


async def take_reply(store, turn_id):
    async with store.tx() as db:
        scope = await db.scalar(select(Outbox.scope).where(Outbox.turn_id == turn_id))
        if not scope:
            return False
        c = await store.lock(db, scope)
        item = await db.get(Outbox, turn_id, populate_existing=True)
        if (
            not item
            or item.status != "pending"
            or item.epoch != c.epoch
            or item.created <= store.now() - store.retention
        ):
            return False
        if await db.scalar(select(has_earlier_reply(scope, item.seq))):
            return False
        item.status = "sending"
        return True


async def receipt(store, turn_id, status, receipt=None):
    async with store.tx() as db:
        values = {
            "status": status,
            "receipt": str(receipt)[:128] if receipt is not None else None,
        }
        if status == "sent":
            scope = await db.scalar(select(Outbox.scope).where(Outbox.turn_id == turn_id))
            if scope:
                c = await store.lock(db, scope)
                item = await db.get(Outbox, turn_id)
                if not item or item.status != "sending":
                    return
                if c.epoch == item.epoch and c.active:
                    task = await db.get(Task, c.active)
                    if task and task.details.get("prompt") == turn_id:
                        task.details = {**task.details, "ready_at": store.now()}
                if c.pending and c.pending.get("prompt") == turn_id:
                    c.pending = {**c.pending, "ready": True, "created": store.now()}
        if status in ("sent", "cancelled", "unknown"):
            values.update(text=None, target=None)
        await db.execute(update(Outbox).where(Outbox.turn_id == turn_id, Outbox.status == "sending").values(**values))


async def reconcile(store, turn_id: str, *, delivered: bool) -> bool:
    """Operator-only: resolve a verified receipt without retrying the business call."""
    async with store.tx() as db:
        scope = await db.scalar(select(Outbox.scope).where(Outbox.turn_id == turn_id))
        if not scope:
            return False
        c = await store.lock(db, scope)
        item = await db.get(Outbox, turn_id)
        if not item or item.status != "unknown":
            return False
        item.status = "sent" if delivered else "cancelled"
        item.text = item.target = None
        if c.pending and c.pending.get("prompt") == turn_id:
            # Never treat replies sent while the receipt was unknown as confirmation.
            c.pending = None
        return True


async def check_sending(store, turn_id):
    async with store.tx() as db:
        item = await db.get(Outbox, turn_id)
        if not item or item.status != "sending":
            raise StaleTurn
        c = await db.get(Conversation, item.scope)
        if c.epoch != item.epoch:
            raise StaleTurn


async def prompt_status(store, turn_id):
    async with store.tx() as db:
        return await db.scalar(select(Outbox.status).where(Outbox.turn_id == turn_id))
