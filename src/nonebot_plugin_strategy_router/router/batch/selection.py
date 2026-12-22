"""Build an anonymous projection and validate the whole answer before publishing work."""

import asyncio
from contextvars import Context
from dataclasses import dataclass, field, replace

from ...batch import BatchDecision
from ...config import FOLLOWUP_TTL
from ...errors import Rejected, StaleTurn
from ...extension import before_request
from ...runtime.log import timed
from ...storage.batch import pending_input, snapshot
from ...storage.models import Turn
from ..binding import Access
from ..context import Candidate, Input, expired
from ..selector import fetch_images
from .projection import project


@dataclass(slots=True, eq=False)
class Entry:
    access: Access
    request: Input
    turn: Turn
    payload: dict | None
    start: float
    ready: asyncio.Future
    context: Context
    send: bool
    position: int = 0
    started: bool = False
    options: dict = field(default_factory=dict)
    deferred: bool = False
    due: float = 0

    @property
    def album(self):
        value = getattr(self.request.event, "media_group_id", None)
        return (self.turn.actor, str(value)) if value is not None else None


async def options(selector, item):
    access, request = item.access, item.request
    store = selector.store
    active = await snapshot(store, item.turn)
    if active and store.now() - active.updated >= min(store.retention, FOLLOWUP_TTL):
        active = None
    if active:
        prior = selector.registry.get(active.route)
        if not prior or prior.spec.context_scope == "local" or active.revision != prior.spec.version:
            return []
    bindings = {
        b.spec.route_id: b
        async for b in selector.eligible(access, request)
        if access.policy.batch != "scene" or b.spec.shareable
    }
    found = []
    if (
        active
        and active.route in bindings
        and access.owns(active)
        and (not access.policy.shared or active.details.get("owner") == access.source.actor)
    ):
        found.append(Candidate(bindings[active.route], active))
    found.extend(Candidate(b) for b in bindings.values())
    return found


async def verify(items, selected=None, *, outbound=False):
    for item in items:
        a = item.access
        if (
            item.ready.done()
            or expired(item.request.attachments, a.store.now())
            or not await a.recheck()
            or not await (pending_input(a.store, item.turn) if outbound else a.store.valid_epoch(item.turn))
        ):
            raise StaleTurn
        for binding in {selected} if selected else {c.binding for c in item.options.values()}:
            if not await a.permits(binding):
                raise StaleTurn


async def authorized(items):
    rejected = set()
    for item in items:
        try:
            await verify([item], outbound=True)
        except StaleTurn:
            rejected.add(item.turn.actor)
    return [item for item in items if item.turn.actor not in rejected]


async def select(selector, items, batch_id):
    excluded = set()
    for item in items:
        try:
            available = await options(selector, item)
        except StaleTurn:
            available = []
        if not available or expired(item.request.attachments, selector.store.now()):
            excluded.add(item.turn.actor)
        item.options = {c.reference: c for c in available}
    fragments = {}
    for item in items:
        if item.turn.actor not in excluded:
            fragments.setdefault(item.turn.actor, []).append(item)
    # Keep a speaker's material together when the provider candidate budget forces a split.
    chunk = []
    count = 0
    groups = []
    deferred = []
    for fragment in fragments.values():
        size = len({ref for i in fragment for ref in i.options})
        if size > 32:
            continue
        if count + size > 32:
            selected, pending = await classify(selector, chunk, batch_id)
            groups.extend(selected)
            deferred.extend(pending)
            chunk = []
            count = 0
        chunk.extend(fragment)
        count += size
    if chunk:
        selected, pending = await classify(selector, chunk, batch_id)
        groups.extend(selected)
        deferred.extend(pending)
    return groups, deferred


async def classify(selector, items, batch_id):
    items.sort(key=lambda i: i.position)
    if not any(i.request.text or selector.uses_images(i.request) for i in items):
        return [], [e for e in items if not e.deferred]
    with timed(
        "batch_decision", batch_id=batch_id, count=len(items), model=getattr(selector.extension, "model", None)
    ) as log:
        async with selector.capacity, asyncio.timeout(selector.config.strategy_router_extension_timeout_seconds):
            if any(selector.uses_images(i.request) for i in items):
                items = await authorized(items)
            fetched = {}
            rejected = set()
            remaining = 10 * 1024 * 1024
            slots = 4
            for item in items:
                if item.turn.actor in rejected or not slots or not selector.uses_images(item.request):
                    continue
                try:
                    images = await fetch_images(
                        replace(item.request, images=item.request.images[:slots]), item.access.bot, remaining=remaining
                    )
                    slots -= len(images)
                except Rejected:
                    rejected.add(item.turn.actor)
                else:
                    fetched[item] = images
                    remaining -= sum(len(data) for _, data in images)
            log["image_bytes"] = 10 * 1024 * 1024 - remaining
            await selector.pace_batch()
            items = [i for i in items if i.turn.actor not in rejected]
            # Projection may await history reads. Shrink and rebuild if consent changed meanwhile.
            while items:
                req, sources = await project(items, fetched)
                allowed = await authorized(items)
                if len(allowed) == len(items):
                    break
                items = allowed
            else:
                return [], []
            if len(req.model_dump_json().encode()) > 131072:
                raise ValueError("Batch projection exceeds request budget")

            async def check():
                await selector.pace_batch()
                await verify(items, outbound=True)

            if any(i.ready.done() for i in items):
                raise StaleTurn
            token = before_request.set(check)
            try:
                result = await selector.extension.select_batch(req)
            finally:
                before_request.reset(token)
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            result = BatchDecision.model_validate(result, strict=True)
            result.validate_partition(req)
        log.update(
            result="validated",
            groups=len(result.selections),
            deferred=len(result.deferred),
            ignored=len(result.ignored),
        )
    groups = []
    for selection in result.selections:
        members = sorted((sources[k] for k in selection.messages), key=lambda e: e.position)
        anchor = sources[selection.anchor]
        if len({(e.turn.scope, e.turn.epoch, e.turn.policy) for e in members}) != 1:
            raise ValueError("Mixed conversation")
        if not any(e.request.text or fetched.get(e) for e in members):
            continue
        groups.append((members, anchor, anchor.options[selection.key]))
    return groups, [sources[k] for k in result.deferred if not sources[k].deferred]
