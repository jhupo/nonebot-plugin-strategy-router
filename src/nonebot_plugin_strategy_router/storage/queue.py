"""FIFO admission, cancellation fences and single-owner turn claims."""

from uuid import uuid4

from sqlalchemy import func, select, update

from ..errors import Rejected, StaleTurn
from .models import Task, Turn
from .store import BUSINESS, PENDING, Claim


async def cancel(db, c, now, actor=None) -> bool:
    """Invalidate pending routing turns and confirmation prompts inside the admission transaction."""
    scope = c.scope
    busy = bool((c.pending and not c.pending.get("expired")) or (c.lease and c.expires > now))
    if not busy:
        busy = bool(await db.scalar(select(Turn.id).where(Turn.scope == scope, Turn.status.in_(PENDING)).limit(1)))
    # A shared participant must not invalidate another author's pending turns.
    turns = update(Turn).where(Turn.scope == scope, Turn.seq < c.serial, Turn.status.in_(PENDING))
    if actor is None:
        c.epoch += 1
    else:
        turns = turns.where(Turn.actor == actor)
    c.version += 1
    c.lease = None
    c.expires = 0
    c.pending = None
    await db.execute(turns.values(status="cancelled", payload=None))
    return busy


async def admit(
    store, identity, *, cancel_current=False, payload=None, access=None, buffered=False, bucket=None, owner=None
):
    scope = identity.scope
    await store.ensure(scope)
    async with store.tx() as db:
        c = await store.lock(db, scope)
        if buffered:
            from .batch import reserve

            await reserve(db, store, bucket, owner)
        if cancel_current and access:
            try:
                await store.guard_policy(db, access)
            except StaleTurn:
                raise Rejected("denied", "permission.expired") from None
        if await db.get(Turn, identity.event_key):
            raise Rejected("duplicate", "")
        scoped = identity.shared and not identity.admin
        if cancel_current and scoped:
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
            running = await db.scalar(
                select(Turn.actor).where(Turn.scope == scope, Turn.status.in_(("running", "executing"))).limit(1)
            )
            if owner != identity.actor or (running and running != identity.actor):
                raise Rejected("denied", "route.denied")
        if not cancel_current and not buffered:
            count = await db.scalar(
                select(func.count()).select_from(Turn).where(Turn.scope == scope, Turn.status.in_(BUSINESS))
            )
            if count >= 1 + store.config.strategy_router_session_queue_size:
                raise Rejected("busy", "error.queue_full")
        c.serial += 1
        status = "buffered" if buffered else "queued"
        if cancel_current:
            status = "cancelled" if await cancel(db, c, store.now(), identity.actor if scoped else None) else "idle"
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
        if not t or t.status != ("running" if replay else "planned" if turn.batch_id else "queued"):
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
        if t and (t.status in ("planned", "queued") or (claim and t.status in PENDING)):
            t.status = "review" if t.status == "executing" else status
            t.payload = None
