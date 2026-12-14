"""Invoke the selected local handler and stage its validated result."""

import asyncio
import time
from uuid import uuid4

from nonebot.adapters import Message

from ..errors import Rejected
from ..events.attachments import expired
from ..i18n import msg
from ..storage.models import Task
from ..storage.tasks import history as history_for
from ..types import RouteContext, RouteResult, TurnResult
from .selection import compatible, version


async def check(access, binding, task=None):
    if not binding or (task and version(binding.spec) != task.revision):
        raise Rejected("unavailable", "route.unavailable")
    if not await access.recheck() or not await access.permits(binding.spec):
        raise Rejected("denied", "route.denied")


async def invoke(binding, request, ctx):
    kwargs = {"ctx": ctx} if binding.with_context else {}
    async with asyncio.timeout(binding.spec.timeout) as deadline:
        try:
            result = await binding.handler(request.payload, **kwargs)
        except Exception as exc:
            # A handler exception is never a router command or a user-facing error.
            raise RuntimeError("Route handler failed") from exc
    if deadline.expired():
        raise TimeoutError
    if isinstance(result, (str, Message)):
        result = RouteResult(result)
    if not isinstance(result, RouteResult):
        raise TypeError("Expected RouteResult, Message or str")
    if result.status == "working" and binding.spec.affinity == "none":
        raise ValueError("An unbound route must complete or ask for input")
    if request.notice and result.status not in ("done", "failed"):
        raise ValueError("Notices cannot create tasks")
    if binding.spec.result_schema and result.status == "done":
        binding.spec.result_schema.model_validate(result.data)
    return result


class RouteExecutor:
    def __init__(self, store, metrics, prompts):
        self.store = store
        self.metrics = metrics
        self.prompts = prompts

    async def execute(self, claim, access, request, stop, binding, task, *, rerouted=False):
        await check(access, binding, task)
        spec = binding.spec
        if expired(request.attachments, self.store.now()):
            raise Rejected("expired", "file.expired")
        if not compatible(binding, request):
            raise Rejected("incompatible", "route.incompatible")
        details = task.details if task else {}
        task_id = task.id if task else uuid4().hex
        history = (
            await history_for(self.store, task) if task and spec.context_scope != "none" else ()
        )
        ctx = RouteContext(
            spec.route_id,
            task_id,
            claim.turn.id,
            history,
            tuple(details.get("missing", ())),
            request.attachments,
            stop,
            details.get("resume_ref"),
            details.get("summary", ""),
            request.text,
            spec.input_schema,
        )
        if not binding.with_context and any(a.previous for a in request.attachments):
            raise Rejected("incompatible", "file.same_message")
        await self.store.verify(claim, route=spec.route_id)
        start = time.monotonic()
        result = await invoke(binding, request, ctx)
        await self.store.verify(claim)
        self.metrics.record("handler", result.status, turn=claim.turn.id, start=start)
        await check(access, binding, task)
        if result.status == "out_of_scope":
            if not task or rerouted:
                return TurnResult("no_match", msg.route.out_of_scope())
            self.prompts.remember(claim, "reroute", request)
            return TurnResult("confirm", msg.prompt.reroute())
        if result.status != "failed" and not request.notice:
            status = {"working": "active", "need_input": "waiting_input", "done": "completed"}[
                result.status
            ]
            claim.task = Task(
                id=task_id,
                scope=claim.scope,
                route=spec.route_id,
                revision=version(spec),
                affinity=spec.affinity,
                status=status,
                updated=self.store.now(),
                details={
                    "missing": list(result.missing) if status == "waiting_input" else [],
                    "summary": result.summary[:512] or details.get("summary", ""),
                    "question": result.question[:256],
                    "resume_ref": result.resume_ref,
                },
            )
            claim.clear = status == "completed" and spec.affinity == "none"
            if spec.context_scope != "none":
                claim.history = {
                    "text": request.text[:4096],
                    "reply": result.display_text[:4096]
                    if isinstance(result.display_text, str)
                    else None,
                    "status": result.status,
                }
        return TurnResult(
            result.status,
            result.display_text,
            spec.route_id,
            task_id if not request.notice else None,
            result.data,
            result.sources,
        )
