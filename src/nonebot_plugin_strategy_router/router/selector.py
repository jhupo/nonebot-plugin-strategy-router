import asyncio

from nonebot_plugin_alconna.uniseg import image_fetch

from ..errors import ExtensionError, Rejected, StaleTurn
from ..extension import before_request
from ..runtime.log import emit, timed
from ..types import RouteDecision, RouteRequest
from .context import Candidate, project


def compatible(binding, request):
    spec = binding.spec
    if request.notice:
        return "notice" in spec.event_types
    if "message" not in spec.event_types:
        return False
    return (not request.text or "text" in spec.accepts) and all(a.kind in spec.accepts for a in request.attachments)


async def fetch_images(request, bot, *, remaining=10 * 1024 * 1024):
    if len(request.images) > 4:
        raise Rejected("too_large", "error.too_large")
    images = []
    for image in request.images:
        if image is None or (image.path and not image.raw):
            raise Rejected("incompatible", "file.image")
        try:
            data = await image_fetch(request.event, bot, request.state, image)
        except Exception:
            raise Rejected("incompatible", "file.image") from None
        if not data:
            raise Rejected("incompatible", "file.image")
        remaining -= len(data)
        if remaining < 0:
            raise Rejected("too_large", "error.too_large")
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            raise Rejected("incompatible", "file.image")
        images.append((mime, data))
    return tuple(images)


class RouteSelector:
    def __init__(self, registry, extension, store):
        self.registry = registry
        self.extension = extension
        self.store = store
        self.config = store.config

        self.capacity = asyncio.Semaphore(min(8, self.config.strategy_router_concurrency))

        self.batch_gate = asyncio.Lock()
        self.last_batch = -1.0

    async def pace_batch(self):
        """Pace batch projections and built-in retries without occupying business slots."""
        async with self.batch_gate:
            loop = asyncio.get_running_loop()
            if delay := max(0, self.last_batch + 0.125 - loop.time()):
                await asyncio.sleep(delay)
            self.last_batch = loop.time()

    def uses_images(self, request):
        return self.config.strategy_router_enable_images and self.extension.supports_images and bool(request.images)

    async def eligible(self, access, request):
        local = incompatible = denied = 0
        for binding in access.candidates(self.registry):
            if binding.spec.context_scope == "local":
                local += 1
            elif not compatible(binding, request):
                incompatible += 1
            elif not await access.permits(binding, request.event):
                denied += 1
            else:
                yield binding
        if local or incompatible or denied:
            emit("eligibility", "excluded", level="DEBUG", local=local, incompatible=incompatible, denied=denied)

    async def resolve(self, claim, access, request, active, bindings):
        current = None
        available = []
        for route, binding in bindings.items():
            if active and active.route == route:
                current = Candidate(binding, active)
                available.append(current)
            if await access.matches.get(binding, request):
                available.append(Candidate(binding))
        emit(
            "candidates", "filtered", routes=sorted({c.binding.spec.route_id for c in available}), count=len(available)
        )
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
        model = getattr(self.extension, "model", None)
        with timed(
            "decision",
            source="extension",
            extension=type(self.extension).__name__,
            model=model if isinstance(model, str) else self.config.strategy_router_model or None,
        ) as fields:
            try:
                async with asyncio.timeout(self.config.strategy_router_extension_timeout_seconds) as budget:
                    context_routes = {c.binding for c in available}
                    result = await self._classify(claim, state, options, access, request, context_routes)
                if budget.expired():
                    raise TimeoutError
            except TimeoutError:
                fields["result"] = "timeout"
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
            selected = candidates.get(result.key)
            fields.update(
                result=result.status,
                route=selected.binding.spec.route_id if selected else None,
                action=selected.action if selected else None,
            )
        return result, candidates

    async def _classify(self, claim, state, options, access, request, context_routes):
        async def verify():
            await self.store.verify(claim)
            if not await access.recheck():
                raise Rejected("denied", "permission.expired")
            for route in context_routes:
                if not await access.permits(route, request.event):
                    raise Rejected("denied", "route.denied")

        async with self.capacity:
            await verify()
            images = ()
            if self.uses_images(request):
                with timed("images", count=len(request.images), level="DEBUG") as log:
                    images = await fetch_images(request, access.bot)
                    log.update(result="loaded", bytes=sum(len(data) for _, data in images))
                await verify()
            token = before_request.set(verify)
            try:
                return await self.extension.select(RouteRequest(state=state, candidates=options, images=images))
            except (ExtensionError, Rejected, StaleTurn):
                raise
            except Exception as exc:
                raise ExtensionError("Extension failed") from exc
            finally:
                before_request.reset(token)
