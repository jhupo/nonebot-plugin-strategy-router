"""Short transactions only. A conversation row fences every ownership change."""

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from nonebot_plugin_orm import get_session
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from ..errors import StaleTurn
from .models import Conversation, History, Outbox, Task, Turn

PENDING = ("queued", "running", "executing")


@dataclass(slots=True)
class Claim:
    turn: Turn
    token: str
    version: int
    active: Task | None
    pending: dict | None
    task: Task | None = None
    history: dict | None = None
    clear: bool = False
    forget: bool = False
    pause: bool = False
    committed: bool = False

    @property
    def scope(self):
        return self.turn.scope


class TaskStore:
    def __init__(self, config, session=get_session, clock=time.time):
        self.config = config
        self.provider_id = config.provider_id
        self.session = session
        self.now = clock
        self.lease = config.strategy_router_lease_seconds
        self.retention = config.strategy_router_retention_days * 86400

    @asynccontextmanager
    async def tx(self):
        async with self.session(expire_on_commit=False) as db, db.begin():
            yield db

    async def check(self):
        async with self.tx() as db:
            for cls in (Conversation, Task, Turn, History, Outbox):
                await db.execute(select(cls).limit(0))

    async def ensure(self, scope):
        try:
            async with self.tx() as db:
                if await db.get(Conversation, scope) is None:
                    db.add(Conversation(scope=scope))
        except IntegrityError:
            # A simultaneous first message may have created the same scope.
            async with self.tx() as db:
                if await db.get(Conversation, scope) is None:
                    raise

    async def lock(self, db, scope):
        # UPDATE also serializes writers on SQLite, where FOR UPDATE is ignored.
        await db.execute(
            update(Conversation)
            .where(Conversation.scope == scope)
            .values(serial=Conversation.serial)
        )
        row = await db.get(Conversation, scope)
        if not row:
            raise StaleTurn
        return row

    async def valid_epoch(self, turn):
        async with self.tx() as db:
            return (
                await db.scalar(select(Conversation.epoch).where(Conversation.scope == turn.scope))
                == turn.epoch
            )

    async def guard(self, db, claim, *, renewing=False):
        c = await self.lock(db, claim.scope)
        if (
            c.epoch != claim.turn.epoch
            or c.lease != claim.token
            or c.expires <= self.now()
            or (not renewing and c.version != claim.version + int(claim.committed))
        ):
            raise StaleTurn
        return c

    async def verify(self, claim, *, renew=False, route=None):
        async with self.tx() as db:
            c = await self.guard(db, claim, renewing=renew)
            if renew:
                c.expires = self.now() + self.lease
            if route:
                await db.execute(
                    update(Turn)
                    .where(Turn.id == claim.turn.id)
                    .values(status="executing", route=route)
                )

    async def commit(self, claim, result, *, deliver=False, target=None):
        async with self.tx() as db:
            c = await self.guard(db, claim)
            scope = c.scope
            t = await db.get(Turn, claim.turn.id)
            if claim.committed or not t or t.status not in ("running", "executing"):
                raise StaleTurn
            c.version += 1
            if claim.pending and claim.pending.get("version") == claim.version:
                claim.pending = {**claim.pending, "version": c.version}
            c.pending = claim.pending
            if claim.forget:
                c.active = c.pending = None
                for cls in (Task, History, Outbox):
                    await db.execute(delete(cls).where(cls.scope == scope))
                await db.execute(
                    update(Turn)
                    .where(Turn.scope == scope, Turn.seq < t.seq)
                    .values(payload=None, route=None, task_id=None)
                )
            elif claim.task or claim.pause or claim.clear:
                if c.active and (claim.pause or (claim.task and c.active != claim.task.id)):
                    await db.execute(
                        update(Task)
                        .where(Task.id == c.active, Task.status.in_(["active", "waiting_input"]))
                        .values(status="suspended")
                    )
                c.active = None
                if claim.task:
                    await db.merge(claim.task)
                    if not claim.clear:
                        c.active = claim.task.id
                    if claim.history:
                        db.add(
                            History(
                                task_id=claim.task.id,
                                scope=scope,
                                seq=t.seq,
                                created=self.now(),
                                content=claim.history,
                            )
                        )
            t.task_id = result.task_id
            t.route = result.route_id
            t.status = result.status
            t.payload = None
            if deliver and result.message is not None:
                db.add(
                    Outbox(
                        scope=scope,
                        seq=t.seq,
                        turn_id=t.id,
                        epoch=t.epoch,
                        status="pending",
                        created=self.now(),
                        text=result.message if isinstance(result.message, str) else None,
                        target=target,
                    )
                )
        claim.committed = True
