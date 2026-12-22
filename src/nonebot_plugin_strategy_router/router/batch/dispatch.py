"""Deliver validated groups through the existing turn scheduler."""

import asyncio
from dataclasses import replace

from ...errors import Rejected, StaleTurn
from ...runtime.log import emit, trace_id
from ...storage import batch
from ...types import DispatchResult, RouteMessage
from .selection import select, verify


async def plan(router, key, entries):
    fresh = {i.turn.actor for i in entries if not i.deferred}
    items = [i for i in entries if i.turn.actor in fresh]
    if not items:
        return [], []
    window, items = await batch.seal(router.store, key, items, router.windows.owner)
    if not items:
        return [], []
    trace_id.set(window.id)
    emit(
        "batch_flush",
        "sealed",
        batch_id=window.id,
        count=len(items),
        wait_ms=round((asyncio.get_running_loop().time() - items[0].start) * 1000),
    )
    groups, deferred = await select(router.controller.routing, items, window.id)
    if router.windows.closed:
        return [], []
    live = [i for i in items if not i.ready.done()]
    groups = [g for g in groups if all(i in live for i in g[0])]
    deferred = [i for i in deferred if i in live]
    groups, retained_ids = await batch.publish(router.store, window, live, groups, {i.turn.id for i in deferred})
    deferred = [i for i in deferred if i.turn.id in retained_ids]
    for i in items:
        i.turn.batch_id = window.id
    return groups, deferred


def aggregate(anchor, members, candidate):
    messages = tuple(RouteMessage(i.request.event, i.request.text, i.request.attachments) for i in members)
    return replace(
        anchor.request,
        messages=messages,
        selection=candidate,
        text="\n".join(m.text for m in messages if m.text),
        attachments=tuple(a for m in messages for a in m.attachments),
    )


async def dispatch(router, members, anchor, candidate, deadline):
    leader = min(members, key=lambda i: i.turn.seq).turn
    result = DispatchResult.ignored("stale_plan")
    try:
        emit(
            "batch_dispatch",
            "selected",
            batch_id=leader.batch_id,
            turn_id=leader.id,
            count=len(members),
            route=candidate.binding.spec.route_id,
        )
        async with asyncio.timeout_at(deadline):
            await verify(members, candidate.binding)
        request = aggregate(anchor, members, candidate)
        result = await router.run(anchor.access, request, anchor.payload, anchor.send, planned=leader, members=members)
    except (StaleTurn, Rejected):
        emit("batch_group", "stale", turn_id=leader.id)
    except Exception as exc:
        emit("batch_group", "failed", error=type(exc).__name__, level="ERROR")
    finally:
        try:
            await batch.discard(router.store, [leader.id])
        finally:
            if (
                anchor.started
                and not result.accepted
                and result.reason not in ("ambient_out_of_scope", "ambient_no_match")
            ):
                result = DispatchResult("review", turn_id=leader.id)
            for i in members:
                if not i.ready.done():
                    i.ready.set_result(result if i is anchor else replace(result, message=None))
