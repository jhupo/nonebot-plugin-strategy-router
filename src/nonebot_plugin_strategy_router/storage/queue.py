"""FIFO admission, cancellation fences and single-owner turn claims."""

from uuid import uuid4

from sqlalchemy import func, select, update

from ..errors import Rejected, StaleTurn
from .models import Outbox, Task, Turn
from .store import PENDING, Claim


async def cancel(db, c, now) -> bool:
    """Invalidate the previous generation inside the admission transaction."""
    scope = c.scope
    busy = bool(c.active or (c.pending and not c.pending.get("expired")) or (c.lease and c.expires > now))
    if not busy:
        busy = bool(await db.scalar(select(Turn.id).where(Turn.scope == scope, Turn.status.in_(PENDING)).limit(1)))
    if not busy:
        busy = bool(
            await db.scalar(select(Outbox.turn_id).where(Outbox.scope == scope, Outbox.status == "pending").limit(1))
        )
    c.epoch += 1
    c.version += 1
    c.lease = None
    c.expires = 0
    c.pending = None
    if c.active:
        await db.execute(
            update(Task)
            .where(Task.id == c.active, Task.scope == scope, Task.status != "completed")
            .values(status="cancelled")
        )
    c.active = None
    await db.execute(
        update(Turn)
        .where(Turn.scope == scope, Turn.seq < c.serial, Turn.status.in_(PENDING))
        .values(status="cancelled", payload=None)
    )
    await db.execute(
        update(Outbox)
        .where(Outbox.scope == scope, Outbox.seq < c.serial, Outbox.status == "pending")
        .values(status="cancelled", text=None, target=None)
    )
    return busy


async def admit(store, identity, *, cancel_current=False, payload=None, access=None):
    scope = identity.scope
    await store.ensure(scope)
    async with store.tx() as db:
        c = await store.lock(db, scope)
        if cancel_current and access:
            try:
                await store.guard_policy(db, access)
            except StaleTurn:
                raise Rejected("denied", "permission.expired") from None
        if await db.get(Turn, identity.event_key):
            raise Rejected("duplicate", "")
        if cancel_current and identity.shared and not identity.admin:
            task = await db.get(Task, c.active) if c.active else None
            owner = (c.pending or {}).get("actor")
            if task and task.status != "completed":
                owner = task.details.get("owner")
            if not owner:
                owner = await db.scalar(
                    select(Turn.actor).where(Turn.scope == scope, Turn.status.in_(PENDING)).order_by(Turn.seq).limit(1)
                )
            if not owner and task:
                owner = task.details.get("owner")
            if owner != identity.actor:
                raise Rejected("denied", "route.denied")
        if not cancel_current:
            count = await db.scalar(
                select(func.count()).select_from(Turn).where(Turn.scope == scope, Turn.status.in_(PENDING))
            )
            if count >= 1 + store.config.strategy_router_session_queue_size:
                raise Rejected("busy", "error.queue_full")
        c.serial += 1
        status = "queued"
        if cancel_current:
            status = "cancelled" if await cancel(db, c, store.now()) else "idle"
        row = Turn(
            scope=scope,
            seq=c.serial,
            epoch=c.epoch,
            id=identity.event_key,
            actor=identity.actor,
            policy=identity.policy,
            created=store.now(),
            status=status,
            payload=payload,
            provider=store.provider_id,
        )
        db.add(row)
        return row


async def claim(store, turn, *, replay=False):
    async with store.tx() as db:
        c = await store.lock(db, turn.scope)
        now = store.now()
        if c.epoch != turn.epoch:
            raise StaleTurn
        t = await db.get(Turn, turn.id)
        if not t or t.status != ("running" if replay else "queued"):
            raise StaleTurn
        if c.lease and c.expires > now:
            if replay:
                raise StaleTurn
            return None
        queue = select(Turn).where(Turn.scope == turn.scope, Turn.status.in_(PENDING)).order_by(Turn.seq).limit(1)
        head = await db.scalar(queue)
        if head is None or head.id != turn.id:
            return None
        c.lease = uuid4().hex
        c.expires = now + store.lease
        t.status = "running"
        active = await db.get(Task, c.active) if c.active else None
        if active and (active.scope != c.scope or active.updated <= now - store.retention):
            active = None
            c.active = None
        return Claim(t, c.lease, c.version, active, c.pending)


async def finish(store, turn, claim=None, status="aborted"):
    async with store.tx() as db:
        c = await store.lock(db, turn.scope)
        if claim:
            if c.lease != claim.token:
                return
            c.lease = None
            c.expires = 0
        t = await db.get(Turn, turn.id)
        if t and (t.status == "queued" or (claim and t.status in PENDING)):
            t.status = "review" if t.status == "executing" else status
            t.payload = None
