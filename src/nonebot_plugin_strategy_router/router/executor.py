"""Prepare a validated local matcher and hand off its isolated resources for background execution."""

from contextlib import AsyncExitStack
from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from nonebot.adapters import Bot, Event

from ..errors import Rejected
from ..matcher import RouteMatcher
from ..runtime.log import emit
from ..storage.models import Task
from ..storage.tasks import history as history_for
from ..storage.tasks import scene_window
from ..types import DispatchResult, RouteContext, RouteMessage
from .context import expired
from .selector import compatible


@dataclass(slots=True)
class PreparedDispatch:
    matcher: RouteMatcher
    bot: Bot
    event: Event
    context: RouteContext
    stack: AsyncExitStack
    cache: dict
    route_id: str
    task_id: str | None
    turn_id: str
    action: str


async def check(access, binding, task=None, *, event=None):
    if not binding or (task and (binding.spec.route_id != task.route or binding.spec.version != task.revision)):
        raise Rejected("unavailable", "route.unavailable")
    if not await access.recheck() or not await access.permits(binding, event):
        raise Rejected("denied", "route.denied")


class RouteExecutor:
    def __init__(self, store, registry):
        self.registry = registry
        self.store = store

    async def prepare(self, claim, access, request, selected, *, source):
        binding, task = selected.binding, selected.task
        await check(access, binding, task, event=request.event)
        spec = binding.spec
        if expired(request.attachments, self.store.now()):
            raise Rejected("expired", "file.expired")
        if not compatible(binding, request):
            raise Rejected("incompatible", "route.incompatible")
        match = await access.matches.get(binding, request)
        if source != "extension":
            emit(
                "decision",
                "matched" if match is not None else "no_match",
                source=source,
                route=spec.route_id if match is not None else None,
                model=None,
                duration_ms=round((monotonic() - access.selection_started) * 1000, 2),
            )
        if match is None:
            raise Rejected("no_match", "route.no_match")
        matcher, cache = match
        details = task.details if task else {}
        task_id = task.id if task else uuid4().hex
        history = await history_for(self.store, task) if task and spec.context_scope != "none" else ()
        scene_history = ()
        if spec.shareable and spec.context_scope == "task" and access.policy.conversation != "personal":
            claim.scene_epoch, rows = await scene_window(self.store, access.policy.history)
            visible = {}
            for row in rows:
                key = row["route"]
                if key not in visible:
                    route = self.registry.get(key)
                    visible[key] = (
                        route
                        and route.spec.shareable
                        and route.spec.context_scope == "task"
                        and await access.permits(route)
                    )
            scene_history = tuple(
                {k: row[k] for k in ("text", "reply", "route")} for row in rows if visible[row["route"]]
            )
        ctx = RouteContext(
            route_id=spec.route_id,
            task_id=task_id,
            turn_id=claim.turn.id,
            history=history,
            attachments=request.attachments,
            summary=details.get("summary", ""),
            text=request.text,
            messages=request.messages
            or (() if request.notice else (RouteMessage(request.event, request.text, request.attachments),)),
            scene_history=scene_history,
        )
        if not binding.with_context and any(a.previous for a in request.attachments):
            raise Rejected("incompatible", "file.same_message")
        if claim.members:
            for member in claim.members:
                if member.ready.done() or not await member.access.permits(binding):
                    raise Rejected("denied", "route.denied")
            if any(m.ready.done() for m in claim.members) or expired(request.attachments, self.store.now()):
                raise Rejected("expired", "file.expired")
        if not request.notice:
            claim.task = Task(
                id=task_id,
                scope=claim.scope,
                route=spec.route_id,
                revision=spec.version,
                affinity=spec.affinity,
                status="completed",
                updated=self.store.now(),
                details={
                    "owner": details.get("owner", access.source.actor),
                    "provider": self.store.provider_id,
                    "context_scope": spec.context_scope,
                    "seq": claim.turn.seq,
                    "epoch": claim.turn.epoch,
                    "summary": (
                        details.get("summary", "")
                        if details.get("provider") == self.store.provider_id
                        and details.get("context_scope") == spec.context_scope
                        else ""
                    ),
                },
            )
            claim.clear = spec.affinity == "none"
            if spec.context_scope != "none":
                claim.history = {
                    "share_with": (
                        self.store.provider_id
                        if (
                            not access.policy.shared
                            and spec.context_scope == "task"
                            and self.store.config.strategy_router_history_turns
                        )
                        else None
                    ),
                    "text": request.text[:4096],
                    "reply": None,
                    "status": "dispatched",
                }
        stack = access.matches.take_stack(binding, request.event)
        claim.prepared = PreparedDispatch(
            matcher=matcher,
            bot=access.bot,
            event=request.event,
            context=ctx,
            stack=stack,
            cache=cache,
            route_id=spec.route_id,
            task_id=task_id if not request.notice else None,
            turn_id=claim.turn.id,
            action=selected.action,
        )
        return DispatchResult(
            "dispatched",
            route_id=spec.route_id,
            task_id=task_id if not request.notice else None,
        )
