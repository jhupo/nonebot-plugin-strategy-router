import asyncio
import time
from types import MappingProxyType

from ..errors import ProviderError, Rejected
from ..events.attachments import accepts
from ..storage.tasks import interrupted
from ..types import RouteDecision
from .context import Candidate, project, version


def compatible(binding, request):
    spec = binding.spec
    if request.notice:
        return "notice" in spec.event_types
    if "message" not in spec.event_types:
        return False
    return (not request.text or "text" in spec.accepts) and accepts(spec, request.attachments)


class RouteSelector:
    def __init__(self, registry, provider, store, metrics):
        self.registry = registry
        self.provider = provider
        self.store = store
        self.config = store.config
        self.metrics = metrics
        self.capacity = asyncio.Semaphore(self.config.strategy_router_provider_concurrency)

    async def eligible(self, access, request):
        for binding in self.registry.snapshot():
            if (
                binding.spec.context_scope != "local"
                and compatible(binding, request)
                and await access.permits(binding, request.event)
                and await access.matches.get(binding, request)
            ):
                yield binding

    async def resumable(self, claim, bindings):
        routes = {
            key: version(b.spec)
            for key, b in bindings.items()
            if b.spec.context_scope == "task" and b.spec.affinity != "none"
        }
        return [Candidate(bindings[t.route], t) for t in await interrupted(self.store, claim, routes)]

    async def decide(self, claim, access, request, active, *, fresh=False):
        bindings = {b.spec.route_id: b async for b in self.eligible(access, request)}
        if not bindings:
            return RouteDecision.no_match(), {}
        current = None
        available = []
        for route, binding in bindings.items():
            if active and active.route == route:
                current = Candidate(binding, active)
                available.append(current)
            available.append(Candidate(binding))
        if not fresh and claim.turn.seq > 1:
            available.extend(await self.resumable(claim, bindings))
        if len(available) > 32 or len(request.text) > 4096 or len(request.attachments) > 32:
            raise Rejected("too_large", "error.too_large")
        candidates = {f"c{i}": item for i, item in enumerate(available, 1)}
        options = {key: item.option() for key, item in candidates.items()}
        state = await project(self.store, request, current)
        start = time.monotonic()
        try:
            async with asyncio.timeout(self.config.strategy_router_provider_timeout_seconds) as budget:
                context_routes = {c.binding for c in available if c.task}
                result = await self._classify(
                    claim, state, MappingProxyType(options), access, request.event, context_routes
                )
            if budget.expired():
                raise TimeoutError
        except TimeoutError:
            raise ProviderError("Provider timeout") from None
        await self.store.verify(claim)
        if asyncio.current_task().cancelling():
            raise asyncio.CancelledError
        try:
            if not isinstance(result, RouteDecision):
                raise TypeError
            result = RouteDecision.model_validate(result, strict=True)
            result.validate_key(candidates)
        except (TypeError, ValueError):
            raise ProviderError("Invalid provider decision") from None
        self.metrics.record("decision", result.status, turn=claim.turn.id, start=start)
        return result, candidates

    async def _classify(self, claim, state, options, access, event, context_routes):
        for attempt in range(2):
            async with self.capacity:
                # Permission may have changed while waiting for capacity or retrying.
                if context_routes:
                    if not await access.recheck():
                        raise Rejected("denied", "permission.expired")
                    for route in context_routes:
                        if not await access.permits(route, event):
                            raise Rejected("denied", "route.denied")
                await self.store.verify(claim)
                try:
                    return await self.provider.decide(state=state, options=options)
                except ProviderError as exc:
                    if not exc.retryable or attempt:
                        raise
                    delay = exc.retry_after
                except Exception as exc:
                    raise ProviderError("Provider failed") from exc
            self.metrics.record("retry", "provider", turn=claim.turn.id)
            await asyncio.sleep(delay)
