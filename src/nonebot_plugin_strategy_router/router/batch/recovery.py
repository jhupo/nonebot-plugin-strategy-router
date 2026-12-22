"""Restore a previously selected group, never reclassify a partial snapshot."""

import asyncio
from contextvars import copy_context
from dataclasses import replace

from ...errors import StaleTurn
from ...runtime.log import emit
from ...storage import recovery
from ...storage.event import plain_event, restore
from ...storage.models import Batch, Turn
from ..binding import Access
from ..context import capture
from .dispatch import aggregate
from .selection import Entry, options, verify


async def replay(router, turn):
    try:
        group = await restore_group(router, turn)
    except (KeyError, TypeError, ValueError, StaleTurn):
        group = None
    if not group:
        await recovery.expire(router.store, turn)
        emit("batch_recovery", "expired", turn_id=turn.id)
        return
    members, anchor, candidate = group
    request = aggregate(anchor, members, candidate)
    result = await router.run(anchor.access, request, anchor.payload, True, replay=turn, members=members)
    emit("batch_recovery", result.status, turn_id=turn.id, batch_id=turn.batch_id)


async def restore_group(router, turn):
    info = turn.payload["batch"]
    ids = info["members"]
    if not ids or len(ids) > 20 or turn.id not in ids or len(set(ids)) != len(ids):
        return None
    async with router.store.tx() as db:
        window = await db.get(Batch, turn.batch_id)
        if not window or info not in window.plan:
            return None
        rows = [await db.get(Turn, k) for k in ids]
    members = []
    loop = asyncio.get_running_loop()
    for row, data in zip(rows, turn.payload["events"], strict=True):
        if not row or row.batch_id != turn.batch_id or row.leader_id != turn.id or row.epoch != turn.epoch:
            return None
        restored = restore(data)
        if not restored:
            return None
        bot, event = restored
        access = Access(bot, event, router.store)
        if not await access.authenticate(event_id=data.get("event_id")):
            return None
        identity = access.identity
        if (
            identity.event_key != row.id
            or identity.scope != turn.scope
            or identity.actor != turn.actor
            or identity.policy != turn.policy
            or not data["ambient"]
            or access.policy.batch == "off"
        ):
            return None
        request = replace(capture(event, bot=bot), ambient=True)
        if request.text != data["text"] or not plain_event(event):
            return None
        item = Entry(access, request, row, data, loop.time(), loop.create_future(), copy_context(), True)
        available = await options(router.controller.routing, item)
        candidate = next(
            (c for c in available if list(c.reference) == info["reference"] and c.action == info["action"]), None
        )
        if (
            not candidate
            or (len(ids) > 1 and not candidate.binding.spec.batch)
            or (candidate.task and candidate.task.details.get("seq") != info["seq"])
        ):
            return None
        item.options = {"selected": candidate}
        members.append(item)
    await verify(members)
    anchor = members[ids.index(info["anchor"])]
    return members, anchor, anchor.options["selected"]
