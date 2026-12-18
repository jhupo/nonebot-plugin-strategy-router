"""Invoke the selected local handler and stage its validated result."""

import asyncio
from time import monotonic
from uuid import uuid4

from nonebot.adapters import Message

from ..errors import Rejected
from ..i18n import msg
from ..runtime.log import emit, timed
from ..storage.models import Task
from ..storage.tasks import history as history_for
from ..storage.tasks import scene_window
from ..types import DispatchResult, RouteContext, RouteResult
from .context import ATTACHMENT_KINDS, expected, expired
from .selector import compatible


async def check(access, binding, task=None, *, event=None):
    if not binding or (task and (binding.spec.route_id != task.route or binding.spec.version != task.revision)):
        raise Rejected("unavailable", "route.unavailable")
    if not await access.recheck() or not await access.permits(binding, event):
        raise Rejected("denied", "route.denied")


async def invoke(matcher, bot, request, ctx, stack, cache):
    binding = type(matcher)
    async with asyncio.timeout(binding.spec.timeout) as deadline:
        try:
            # Close rule and handler dependencies before staging any task or reply.
            async with stack.pop_all() as resources:
                result = await matcher.execute(bot, request.event, ctx, resources, cache)
        except Exception as exc:
            # A handler exception is never a router command or a user-facing error.
            raise RuntimeError("Route handler failed") from exc
    if deadline.expired():
        raise TimeoutError
    if not matcher.handled and result is None:
        raise Rejected("no_match", "route.no_match")
    if matcher.waiting:
        if request.notice or isinstance(result, RouteResult):
            raise ValueError("Invalid native suspension")
        return RouteResult(result, "need_input", question=result if isinstance(result, str) else "")
    if result is None or isinstance(result, (str, Message)):
        result = RouteResult(result)
    if not isinstance(result, RouteResult):
        raise TypeError("Expected RouteResult, Message or str")
    if result.status == "need_input" and (not result.missing or not result.message):
        raise ValueError("Missing input fields or prompt")
    if result.status == "need_input" and ATTACHMENT_KINDS.intersection(result.missing) - binding.spec.accepts:
        raise ValueError("Cannot request an attachment the route does not accept")
    if result.status == "working" and binding.spec.affinity == "none":
        raise ValueError("An unbound route must complete or ask for input")
    if request.notice and result.status not in ("done", "failed"):
        raise ValueError("Notices cannot create tasks")
    return result


class RouteExecutor:
    def __init__(self, store, interactions, prompts, registry):
        self.registry = registry
        self.store = store
        self.interactions = interactions
        self.prompts = prompts

    async def execute(self, claim, access, request, stop, selected, *, source, rerouted=False):
        binding, task = selected.binding, selected.task
        await check(access, binding, task, event=request.event)
        spec = binding.spec
        if expired(request.attachments, self.store.now()):
            raise Rejected("expired", "file.expired")
        if not compatible(binding, request):
            raise Rejected("incompatible", "route.incompatible")
        if task and not (request.ambient and access.policy.direct):
            local = binding()
            if task.details.get("native"):
                if task.details.get("waiter") != access.source.actor:
                    raise Rejected("denied", "route.denied")
                self.interactions.restore(task, local)
            request.ensure_prefix(access.bot)
            local.state.update(request.state)
            match = local, {}
        else:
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
        if (needs := expected(task)) and not set(needs).intersection(a.kind for a in request.attachments):
            if request.ambient:
                return DispatchResult.ignored("ambient_missing_attachment")
            # No handler will run. Finish rule cleanup before changing task ownership.
            await access.matches.stack.aclose()
            await check(access, binding, task, event=request.event)
            if task.status == "suspended":
                task.status = "waiting_input"
                task.updated = self.store.now()
                claim.task = task
                claim.clear = False
            return DispatchResult("need_input", msg.file.missing(), task.route, task.id)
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
            missing=tuple(details.get("missing", ())),
            attachments=request.attachments,
            cancelled=stop,
            resume_ref=details.get("resume_ref"),
            summary=details.get("summary", ""),
            text=request.text,
            scene_history=scene_history,
        )
        if not binding.with_context and any(a.previous for a in request.attachments):
            raise Rejected("incompatible", "file.same_message")
        await self.store.verify(claim, route=spec.route_id)
        try:
            with timed(
                "handler",
                route=spec.route_id,
                action=selected.action,
                task_id=task_id if not request.notice else None,
                turn_id=claim.turn.id,
            ) as fields:
                result = await invoke(matcher, access.bot, request, ctx, access.matches.stack, cache)
                fields["result"] = result.status
        except TimeoutError as exc:
            raise Rejected("timeout", "error.timeout") from exc
        await self.store.verify(claim)
        await check(access, binding, task, event=request.event)
        if result.status == "out_of_scope":
            if request.ambient:
                return DispatchResult.ignored("ambient_out_of_scope")
            if not task or rerouted or access.policy.direct or not access.owns(task) or spec.context_scope == "local":
                return DispatchResult("no_match", msg.route.out_of_scope())
            self.prompts.remember(claim, "reroute", request)
            return DispatchResult("confirm", msg.prompt.reroute())
        if result.status != "failed" and not request.notice:
            status = {"working": "active", "need_input": "waiting_input", "done": "completed"}[result.status]
            claim.task = Task(
                id=task_id,
                scope=claim.scope,
                route=spec.route_id,
                revision=spec.version,
                affinity=spec.affinity,
                status=status,
                updated=self.store.now(),
                details={
                    "owner": details.get("owner", access.source.actor),
                    "waiter": access.source.actor,
                    "native": self.interactions.stage(claim, matcher) if matcher.waiting else None,
                    "provider": self.store.provider_id,
                    "context_scope": spec.context_scope,
                    "seq": claim.turn.seq,
                    "epoch": claim.turn.epoch,
                    "missing": list(result.missing) if status == "waiting_input" else [],
                    "summary": result.summary[:512]
                    or (
                        details.get("summary", "")
                        if details.get("provider") == self.store.provider_id
                        and details.get("context_scope") == spec.context_scope
                        else ""
                    ),
                    "question": result.question[:256],
                    "resume_ref": result.resume_ref,
                },
            )
            claim.clear = status == "completed" and spec.affinity == "none"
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
                    "reply": result.message[:4096] if isinstance(result.message, str) else None,
                    "status": result.status,
                }
        return DispatchResult(
            result.status,
            result.message,
            spec.route_id,
            task_id if not request.notice else None,
        )
