import asyncio
import time
from types import MappingProxyType

from ..errors import ProviderError, Rejected
from ..events.attachments import accepts
from ..types import RouteDecision, RouteOption, RouteState


def compatible(binding, request):
    spec = binding.spec
    if request.notice:
        return "notice" in spec.event_types
    if "message" not in spec.event_types:
        return False
    return (not request.text or "text" in spec.accepts) and accepts(spec, request.attachments)


def version(spec):
    return f"{spec.revision}:{spec.resume_version}"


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

    async def decide(self, claim, access, request, active):
        candidates = {}
        options = {}
        async for binding in self.eligible(access, request):
            spec = binding.spec
            for continuation in (
                [True, False] if active and active.route == spec.route_id else [False]
            ):
                key = f"c{len(options) + 1}"
                options[key] = RouteOption(
                    description=spec.description,
                    when_to_use=spec.when_to_use,
                    when_not_to_use=spec.when_not_to_use,
                    continuation=continuation,
                )
                candidates[key] = (binding, continuation)
        if not options:
            return RouteDecision.no_match(), candidates
        if len(options) > 32 or len(request.text) > 4096 or len(request.attachments) > 32:
            raise Rejected("too_large", "error.too_large")
        details = (
            active.details
            if active
            and self.registry.get(active.route).spec.context_scope == "task"
            and any(opt.continuation for opt in options.values())
            else {}
        )
        state = RouteState(
            text=request.text,
            attachments=tuple(a.kind for a in request.attachments),
            summary=details.get("summary", "")[:512],
            question=details.get("question", "")[:256],
        )
        start = time.monotonic()
        try:
            async with asyncio.timeout(
                self.config.strategy_router_provider_timeout_seconds
            ) as budget:
                result = await self._classify(claim, state, MappingProxyType(options))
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

    async def _classify(self, claim, state, options):
        for attempt in range(2):
            async with self.capacity:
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
