"""Bounded ambient windows. Only an anchor can invoke a business matcher."""

import asyncio
from contextvars import copy_context
from dataclasses import replace
from itertools import count
from uuid import uuid4
from weakref import WeakValueDictionary

from ...errors import Rejected
from ...extension import BatchExtension
from ...runtime.log import emit, trace_id
from ...storage import batch, queue
from ...types import DispatchResult
from ..scope import digest
from .dispatch import dispatch, plan
from .selection import Entry

IDLE = 0.8
WINDOW = 3.0
DEFER = 2.0
DEADLINE = 12.0


def full(items):
    return (
        len(items) > 20
        or sum(len(i.request.text) for i in items) > 8192
        or sum(len(i.request.attachments) for i in items) > 32
    )


class Windows:
    def __init__(self, router):
        self.router = router
        self.store = router.store
        self.sequence = count()
        self.owner = uuid4().hex
        self.windows = {}
        self.timers = {}
        self.pending = {}
        self.jobs = set()
        self.slots = WeakValueDictionary()
        self.tails = {}
        self.closed = False
        self.used = False
        self.resident = 0

    def spawn(self, coro, context=None):
        job = asyncio.create_task(coro, context=context)
        self.jobs.add(job)
        job.add_done_callback(self.finished)

    def finished(self, job):
        self.jobs.discard(job)
        if not job.cancelled() and (error := job.exception()):
            emit("batch", "failed", error=type(error).__name__, level="ERROR")

    async def submit(self, access, request, payload, send, start, position):
        policy = access.policy
        identity = access.identity
        if not isinstance(self.router.extension, BatchExtension):
            emit("batch", "unsupported", level="WARNING")
            return DispatchResult.ignored("batch_unsupported")
        resident = sum(
            len(v)
            for a in request.attachments
            for v in a.segment.data.values()
            if isinstance(v, (bytes, bytearray, str))
        )
        if resident + self.resident > 32 * 1024 * 1024:
            return DispatchResult.ignored("batch_media_limit")
        if len(request.text) > 4096 or len(request.attachments) > 32:
            return DispatchResult.ignored("batch_too_large")
        prior = self.pending.get(identity.event_key)
        if prior:
            return replace(await asyncio.shield(prior.ready), message=None)
        scene = policy.history
        if (
            self.closed
            or len(self.pending) >= 512
            or sum(i.access.policy.history == scene for i in self.pending.values()) >= 40
        ):
            return DispatchResult.ignored("batch_busy")
        allowed = []
        for binding in access.candidates(self.router.registry):
            spec = binding.spec
            if (
                spec.context_scope != "local"
                and (policy.batch != "scene" or spec.shareable)
                and await access.permits(binding)
            ):
                allowed.append((spec.route_id, spec.version))
        if not allowed:
            return DispatchResult.ignored("batch_no_candidates")
        key = digest(
            scene,
            self.store.provider_id,
            policy.batch,
            allowed,
            identity.actor if policy.batch == "actor" else None,
            send,
        )
        try:
            self.used = True
            turn = await queue.admit(self.store, identity, buffered=True, bucket=key, owner=self.owner)
        except Rejected as exc:
            if exc.status != "duplicate":
                raise
            prior = self.pending.get(identity.event_key)
            if prior:
                return replace(await asyncio.shield(prior.ready), message=None)
            return await batch.duplicate(self.store, identity)
        item = Entry(
            access,
            request,
            turn,
            payload,
            start,
            asyncio.get_running_loop().create_future(),
            position=position,
            context=copy_context(),
            send=send,
        )
        self.pending[turn.id] = item
        self.resident += resident
        try:
            if (
                self.closed
                or self.resident > 32 * 1024 * 1024
                or len(self.pending) > 512
                or sum(i.access.policy.history == scene for i in self.pending.values()) > 40
            ):
                await self.drop([item], "closed" if self.closed else "batch_busy")
            else:
                self.add(key, item)
            return await asyncio.shield(item.ready)
        except asyncio.CancelledError:
            if not item.started and not item.ready.done():
                item.ready.set_result(DispatchResult.ignored("cancelled"))
                await batch.discard(self.store, [turn.id])
            raise
        finally:
            self.pending.pop(turn.id, None)
            self.resident -= resident

    def add(self, key, item):
        current = self.windows.get(key, [])
        if current and full([*current, item]):
            # Carry an open album across a capacity boundary rather than publishing half of it.
            carry = [i for i in current if item.album and i.album == item.album]
            self.windows[key] = [i for i in current if i not in carry]
            self.flush(key, force=True)
            if full([*carry, item]):
                self.spawn(self.drop([*carry, item], "batch_album_limit"))
                return
            if carry:
                self.windows[key] = carry
        entries = self.windows.setdefault(key, [])
        entries[:] = [i for i in entries if not i.ready.done()]
        entries.append(item)
        emit(
            "batch_collect",
            "deferred" if item.deferred else "buffered",
            turn_id=item.turn.id,
            count=len(entries),
            level="DEBUG",
        )
        entries.sort(key=lambda i: i.position)
        loop = asyncio.get_running_loop()
        fresh = [i for i in entries if not i.deferred]
        when = min(i.due if i.deferred else i.start + WINDOW for i in entries)
        if fresh:
            when = min(when, loop.time() + IDLE)
        if old := self.timers.pop(key, None):
            old.cancel()
        if (fresh and len(entries) >= 20 and not item.album) or when <= loop.time():
            self.flush(key)
        else:
            self.timers[key] = loop.call_at(when, self.flush, key)

    def flush(self, key, force=False):
        if old := self.timers.pop(key, None):
            old.cancel()
        entries = [i for i in self.windows.pop(key, []) if not i.ready.done()]
        now = asyncio.get_running_loop().time()
        fresh = {i.turn.actor for i in entries if not i.deferred}
        waiting = [i for i in entries if not force and i.deferred and i.turn.actor not in fresh and i.due > now]
        entries = [i for i in entries if i not in waiting]
        if waiting:
            self.windows[key] = waiting
            self.timers[key] = asyncio.get_running_loop().call_at(min(i.due for i in waiting), self.flush, key)
        if entries:
            scene = entries[0].access.policy.history
            context = copy_context()
            context.run(trace_id.set, None)
            actors = {(scene, i.turn.actor) for i in entries}
            previous = {self.tails[a] for a in actors if a in self.tails}
            done = asyncio.get_running_loop().create_future()
            for actor in actors:
                self.tails[actor] = done
            self.spawn(self.schedule(key, scene, entries, actors, previous, done), context)

    async def schedule(self, key, scene, entries, actors, previous, done):
        try:
            async with asyncio.timeout_at(min(i.start for i in entries) + DEADLINE):
                if previous:
                    await asyncio.wait(previous)
                # A predecessor may have deferred material while this window was already sealed locally.
                waiting = self.windows.get(key, [])
                for item in waiting.copy():
                    if item.deferred and (scene, item.turn.actor) in actors and not full([*entries, item]):
                        waiting.remove(item)
                        entries.append(item)
                entries.sort(key=lambda i: i.position)
                # Wait for an earlier plan to commit before projecting the next follow-up.
                # A deferred item can itself be the FIFO head; never wait on its successors.
                first = {}
                for entry in entries:
                    first.setdefault(entry.turn.actor, entry.turn.seq)
                prior = [
                    i.ready
                    for i in self.pending.values()
                    if i.turn.actor in first
                    and i.access.policy.history == scene
                    and i.turn.batch_id
                    and not i.deferred
                    and i.turn.seq < first[i.turn.actor]
                    and not i.ready.done()
                ]
                if prior:
                    await asyncio.wait(prior)
                slots = self.slots.setdefault(scene, asyncio.Semaphore(2))
                async with slots:
                    await self.decide(key, [i for i in entries if not i.ready.done()])
        except TimeoutError:
            await self.drop(entries, "batch_timeout")
        finally:
            done.set_result(None)
            for actor in actors:
                if self.tails.get(actor) is done:
                    del self.tails[actor]

    async def drop(self, items, reason):
        pending = [i for i in items if not i.ready.done() and not i.started]
        for i in pending:
            i.ready.set_result(DispatchResult.ignored(reason))
        await batch.discard(self.store, [i.turn.id for i in pending])

    async def decide(self, key, entries):
        if not entries:
            return
        retained = set()
        reason = "batch_ignored"
        try:
            async with asyncio.timeout_at(min(i.start for i in entries) + DEADLINE):
                groups, deferred = await plan(self.router, key, entries)
                for i in deferred:
                    i.deferred = True
                    i.due = min(i.start + DEADLINE, asyncio.get_running_loop().time() + DEFER)
                    retained.add(i)
                    self.add(key, i)
                for members, anchor, candidate in groups:
                    for member in members:
                        member.deferred = False
                    retained.update(members)
                    self.spawn(
                        dispatch(self.router, members, anchor, candidate, min(i.start for i in members) + DEADLINE),
                        anchor.context,
                    )
        except Exception as exc:
            reason = "batch_" + type(exc).__name__
            emit("batch", "rejected", error=type(exc).__name__, level="WARNING")
        finally:
            if retained or reason == "batch_ignored":
                emit("batch_flush", "settled", count=len(entries), retained=len(retained), level="DEBUG")
            await self.drop([i for i in entries if i not in retained], reason)

    async def invalidate(self, namespace):
        for item in list(self.pending.values()):
            if item.access.source.namespace == namespace and not item.started and not await item.access.recheck():
                await self.drop([item], "policy_changed")

    def expedite(self, identity):
        for key, items in list(self.windows.items()):
            if any(i.turn.scope == identity.scope and i.turn.actor == identity.actor for i in items):
                self.flush(key)

    async def interrupt(self, identity, before):
        items = [
            i
            for i in self.pending.values()
            if i.turn.seq < before
            and i.turn.scope == identity.scope
            and (identity.admin or i.turn.actor == identity.actor)
            and not i.started
        ]
        await self.drop(items, "batch_interrupted")

    async def close(self):
        self.closed = True
        for timer in self.timers.values():
            timer.cancel()
        self.timers.clear()
        self.windows.clear()
        await self.drop(list(self.pending.values()), "closed")
        if self.jobs:
            _, pending = await asyncio.wait(tuple(self.jobs), timeout=5)
            for job in pending:
                job.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if self.used:
            await batch.release(self.store, self.owner)
