import asyncio
import time

from nonebot import logger

from ..config import TASK_TTL
from ..errors import ExtensionError, Rejected, StaleTurn
from ..extension import before_request
from ..storage.tasks import suspended
from ..types import RouteDecision, RouteRequest
from .context import Candidate, project


def compatible(binding, request):
    spec = binding.spec
    if request.notice:
        return "notice" in spec.event_types
    if "message" not in spec.event_types:
        return False
    return (not request.text or "text" in spec.accepts) and all(a.kind in spec.accepts for a in request.attachments)


class RouteSelector:
    def __init__(self, registry, extension, store, interactions):
        self.interactions = interactions
        self.registry = registry
        self.extension = extension
        self.store = store
        self.config = store.config

        self.capacity = asyncio.Semaphore(min(8, self.config.strategy_router_concurrency))

    async def eligible(self, access, request):
        for binding in access.candidates(self.registry):
            if (
                binding.spec.context_scope != "local"
                and compatible(binding, request)
                and await access.permits(binding, request.event)
            ):
                yield binding

    async def resumable(self, claim, bindings):
        routes = {
            key: b.spec.version
            for key, b in bindings.items()
            if b.spec.context_scope == "task" and b.spec.affinity != "none"
        }
        if not routes:
            return []
        found = []
        cutoff = self.store.now() - min(self.store.retention, TASK_TTL)
        async for task in suspended(
            self.store,
            claim.scope,
            routes=routes,
            epoch=claim.turn.epoch,
            cutoff=cutoff,
            fingerprint=self.store.provider_id,
        ):
            if claim.access and not claim.access.owns(task):
                continue
            if task.details.get("prompt") and task.details.get("ready_at") is None:
                continue
            if task.details.get("native") and (
                not self.interactions.available(task) or task.details.get("waiter") != claim.access.source.actor
            ):
                continue
            found.append(Candidate(bindings[task.route], task))
            if len(found) == 3:
                break
        return found

    async def resolve(self, claim, access, request, active, *, fresh=False):
        bindings = {b.spec.route_id: b async for b in self.eligible(access, request)}
        if not bindings:
            return RouteDecision.no_match(), {}
        restricted = active and active.status != "completed" and not access.owns(active)
        current = None
        available = []
        for route, binding in bindings.items():
            if active and active.route == route:
                current = Candidate(binding, active)
                available.append(current)
            if not restricted and await access.matches.get(binding, request):
                available.append(Candidate(binding))
        if not restricted and not fresh and claim.turn.seq > 1:
            available.extend(await self.resumable(claim, bindings))
        if not available:
            return RouteDecision.no_match(), {}
        if len(available) > 32 or len(request.text) > 4096 or len(request.attachments) > 32:
            raise Rejected("too_large", "error.too_large")
        candidates = {f"c{i}": item for i, item in enumerate(available, 1)}
        new_routes = {c.binding.spec.route_id for c in available if not c.task}
        ordered = sorted(new_routes) + sorted(bindings.keys() - new_routes)
        groups = {route: f"g{i}" for i, route in enumerate(ordered, 1)}
        options = {
            key: item.option(groups[item.binding.spec.route_id], shared=access.policy.shared)
            for key, item in candidates.items()
        }
        state = await project(self.store, request, current, shared=access.policy.shared)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.config.strategy_router_extension_timeout_seconds) as budget:
                context_routes = {c.binding for c in available}
                result = await self._classify(claim, state, options, access, request.event, context_routes)
            if budget.expired():
                raise TimeoutError
        except TimeoutError:
            raise ExtensionError("Extension timeout") from None
        await self.store.verify(claim)
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        try:
            if not isinstance(result, RouteDecision):
                raise TypeError
            result = RouteDecision.model_validate(result, strict=True)
            result.validate_key(candidates)
        except (TypeError, ValueError):
            raise ExtensionError("Invalid provider decision") from None
        logger.info(
            "strategy-router phase=decision result={} duration_ms={:.1f}",
            result.status,
            (time.monotonic() - start) * 1000,
        )
        return result, candidates

    async def _classify(self, claim, state, options, access, event, context_routes):
        async def verify():
            await self.store.verify(claim)
            if not await access.recheck():
                raise Rejected("denied", "permission.expired")
            for route in context_routes:
                if not await access.permits(route, event):
                    raise Rejected("denied", "route.denied")

        async with self.capacity:
            await verify()
            token = before_request.set(verify)
            try:
                return await self.extension.select(RouteRequest(state=state, candidates=options))
            except (ExtensionError, Rejected, StaleTurn):
                raise
            except Exception as exc:
                raise ExtensionError("Extension failed") from exc
            finally:
                before_request.reset(token)
