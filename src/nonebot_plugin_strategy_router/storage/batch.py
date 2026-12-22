"""Fence frozen windows and publish their complete partitions in short transactions."""

import json
from uuid import uuid4

from sqlalchemy import delete, select, update

from ..errors import Rejected, StaleTurn
from ..types import DispatchResult
from .models import Batch, Conversation, Task, Turn
from .store import BUFFERED


async def referenced_task(store, turn, event_key, receipt):
    """Match only original member messages from this actor and policy generation."""
    if not event_key:
        return None
    async with store.tx() as db:
        row = await db.scalar(
            select(Turn).where(
                Turn.id == event_key,
                Turn.scope == turn.scope,
                Turn.actor == turn.actor,
                Turn.epoch == turn.epoch,
                Turn.policy == turn.policy,
                Turn.provider == store.provider_id,
                Turn.seq < turn.seq,
                Turn.created > store.now() - store.retention,
            )
        )
        if not row:
            return None
        if row.status == "linked":
            row = await db.get(Turn, row.leader_id)
        if row and row.status in ("dispatched", "done", "working", "need_input"):
            return row.task_id
        return None


async def pending_input(store, turn):
    async with store.tx() as db:
        return bool(
            await db.scalar(
                select(Turn.id)
                .join(Conversation, Conversation.scope == Turn.scope)
                .where(Turn.id == turn.id, Turn.epoch == Conversation.epoch, Turn.status.in_(("buffered", "deferred")))
            )
        )


async def snapshot(store, turn):
    async with store.tx() as db:
        c = await db.get(Conversation, turn.scope)
        if not c or c.epoch != turn.epoch or (c.pending and not c.pending.get("expired")):
            raise StaleTurn
        return await db.get(Task, c.active) if c.active else None


async def _lock(store, db, items):
    for scope in sorted({i.turn.scope for i in items}):
        await store.lock(db, scope)
    rows = {}
    for item in items:
        row = await db.get(Turn, item.turn.id, with_for_update=True)
        if not row or row.status not in ("buffered", "deferred") or row.epoch != item.turn.epoch:
            continue
        rows[row.id] = row
    return rows


async def seal(store, bucket, items, owner):
    now = store.now()
    batch = Batch(
        id=uuid4().hex, bucket=bucket, token=uuid4().hex, expires=now + 12, sealed=now, status="selecting", plan=[]
    )
    async with store.tx() as db:
        rows = await _lock(store, db, items)
        fence = await db.get(Batch, bucket[:32], with_for_update=True)
        if not fence or fence.token != owner or fence.expires <= now:
            raise StaleTurn
        db.add(batch)
        for pos, row in enumerate(rows.values()):
            row.batch_id = batch.id
            row.batch_pos = pos
    return batch, [i for i in items if i.turn.id in rows]


async def publish(store, batch, items, groups, deferred):
    async with store.tx() as db:
        rows = await _lock(store, db, items)
        current = await db.get(Batch, batch.id, with_for_update=True)
        if (
            not current
            or current.token != batch.token
            or current.status != "selecting"
            or current.expires <= store.now()
        ):
            raise StaleTurn
        rows = {k: row for k, row in rows.items() if row.batch_id == batch.id}
        groups = [g for g in groups if all(i.turn.id in rows for i in g[0])]
        for row in rows.values():
            row.status = "deferred" if row.id in deferred else "ignored"
            row.payload = None
        plan = []
        for members, anchor, candidate in groups:
            leader = min(members, key=lambda i: i.turn.seq).turn.id
            for item in members:
                row = rows[item.turn.id]
                row.leader_id = leader
                row.status = "planned" if row.id == leader else "linked"
            info = {
                "leader": leader,
                "anchor": anchor.turn.id,
                "members": [i.turn.id for i in members],
                "reference": list(candidate.reference),
                "action": candidate.action,
                "seq": candidate.task.details.get("seq") if candidate.task else None,
            }
            plan.append(info)
            if all(i.payload for i in members):
                payload = {"batch": info, "events": [i.payload for i in members]}
                if len(json.dumps(payload, ensure_ascii=False).encode()) <= 512 * 1024:
                    rows[leader].payload = payload
        current.plan = plan
        current.status = "planned" if plan else "closed"
    return groups, deferred.intersection(rows)


async def discard(store, ids):
    if ids:
        async with store.tx() as db:
            leaders = list(await db.scalars(select(Turn.leader_id).where(Turn.id.in_(ids), Turn.status == "linked")))
            await db.execute(
                update(Turn)
                .where(Turn.id.in_([*ids, *leaders]), Turn.status.in_(BUFFERED))
                .values(status="ignored", payload=None)
            )


async def reserve(db, store, bucket, owner):
    now = store.now()
    row = await db.get(Batch, bucket[:32], with_for_update=True)
    if not row:
        row = Batch(id=bucket[:32], bucket=bucket, status="owner", plan=[], sealed=now)
        db.add(row)
    elif row.token != owner and row.expires > now:
        raise Rejected("batch_owner", "")
    row.token = owner
    row.expires = now + 12


async def release(store, owner):
    async with store.tx() as db:
        await db.execute(delete(Batch).where(Batch.token == owner, Batch.status == "owner"))


async def duplicate(store, identity):
    async with store.tx() as db:
        row = await db.get(Turn, identity.event_key)
        if row and row.leader_id:
            row = await db.get(Turn, row.leader_id)
        return DispatchResult(
            "duplicate",
            accepted=bool(
                row and row.status in {"dispatched", "executing", "review", "done", "working", "need_input", "failed"}
            ),
        )


async def withdraw(store, event_key):
    """Fence an unclaimed group, including a linked message or a recovered plan."""
    async with store.tx() as db:
        scope = await db.scalar(select(Turn.scope).where(Turn.id == event_key))
        if not scope:
            return False
        await store.lock(db, scope)
        row = await db.get(Turn, event_key, with_for_update=True)
        if not row or (not row.batch_id and row.status != "buffered"):
            return False
        leader = row.leader_id or row.id
        result = await db.execute(
            update(Turn)
            .where(Turn.id == leader, Turn.scope == scope, Turn.status.in_((*BUFFERED, "running")))
            .values(status="ignored", payload=None)
        )
        return bool(result.rowcount)
