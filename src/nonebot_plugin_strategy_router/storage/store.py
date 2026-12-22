"""Short transactions only. A conversation row fences every ownership change."""

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from nonebot_plugin_orm import get_session
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from ..errors import StaleTurn
from .models import Batch, Conversation, History, Outbox, RouteBinding, RouteGroup, Task, Turn

BUSINESS = ("queued", "running", "executing")
BUFFERED = ("buffered", "deferred", "planned")
PENDING = BUSINESS + BUFFERED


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
    committed: bool = False
    prepared: object | None = None
    access: object | None = None
    members: tuple = ()
    scene_epoch: int | None = None

    @property
    def scope(self):
        return self.turn.scope


class TaskStore:
    def __init__(self, config, session=get_session, clock=time.time):
        self.config = config
        self.provider_id = config.provider_id
        self.session = session
        self.now = clock
        self.lease = 30
        self.retention = config.strategy_router_retention_days * 86400

    @asynccontextmanager
    async def tx(self):
        async with self.session(expire_on_commit=False) as db, db.begin():
            yield db

    async def check(self):
        async with self.tx() as db:
            for cls in (Conversation, Task, Turn, History, Outbox, RouteGroup, RouteBinding, Batch):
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
        await db.execute(update(Conversation).where(Conversation.scope == scope).values(serial=Conversation.serial))
        # Use a locking read so repeatable-read transactions don't snapshot policy before guard_policy.
        row = await db.get(Conversation, scope, with_for_update=True)
        if not row:
            raise StaleTurn
        return row

    async def guard_policy(self, db, access):
        # The conversation write already fences SQLite writers. On row-locking databases
        # concurrent commits can share this lock; configuration edits take it exclusively.
        await db.execute(
            select(Conversation.scope).where(Conversation.scope == access.source.namespace).with_for_update(read=True)
        )
        if not await access.recheck(db):
            raise StaleTurn

    async def valid_epoch(self, turn):
        async with self.tx() as db:
            return await db.scalar(select(Conversation.epoch).where(Conversation.scope == turn.scope)) == turn.epoch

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
                changed = await db.execute(
                    update(Turn)
                    .where(Turn.id == claim.turn.id, Turn.status == "running")
                    .values(status="executing", route=route)
                )
                if not changed.rowcount:
                    raise StaleTurn

    async def clear_scene(self, db, key):
        counter = await self.lock(db, key)
        counter.epoch += 1
        await db.execute(delete(History).where(History.scope == key))

    async def activate_prompt(self, scope, epoch, token, version) -> None:
        async with self.tx() as db:
            c = await self.lock(db, scope)
            if (
                c.epoch == epoch
                and c.version == version
                and c.pending
                and c.pending.get("token") == token
                and not c.pending.get("ready", True)
            ):
                c.pending = {**c.pending, "ready": True, "created": self.now()}

    async def expire_prompt(self, scope, epoch, token, version) -> None:
        async with self.tx() as db:
            c = await self.lock(db, scope)
            if c.epoch == epoch and c.version == version and c.pending and c.pending.get("token") == token:
                c.pending = None

    async def commit(self, claim, result):
        async with self.tx() as db:
            c = await self.guard(db, claim)
            access = claim.access
            if access:
                await self.guard_policy(db, access)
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
                if access and access.policy.shared:
                    await self.clear_scene(db, access.policy.history)
                for cls in (Task, History, Outbox):
                    await db.execute(delete(cls).where(cls.scope == scope))
                await db.execute(
                    update(Turn)
                    .where(Turn.scope == scope, Turn.seq < t.seq)
                    .values(payload=None, route=None, task_id=None)
                )
            elif claim.task or claim.clear:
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
                        if claim.scene_epoch is not None:
                            counter = await self.lock(db, access.policy.history)
                            if counter.epoch != claim.scene_epoch:
                                raise StaleTurn
                            counter.serial += 1
                            db.add(
                                History(
                                    scope=counter.scope,
                                    task_id=counter.scope[:32],
                                    seq=counter.serial,
                                    created=self.now(),
                                    content={
                                        "route": claim.task.route,
                                        "actor": t.actor,
                                        "text": claim.history["text"],
                                        "reply": None,
                                    },
                                )
                            )
            t.task_id = result.task_id
            t.route = result.route_id
            t.status = result.status
            t.payload = None
        claim.committed = True
