"""Route-local NoneBot matchers, never registered as global event listeners."""

from contextlib import AsyncExitStack

from nonebot.dependencies import Dependent, Param
from nonebot.exception import FinishedException, PausedException, RejectedException
from nonebot.matcher import Matcher, current_handler
from nonebot.params import DependParam
from nonebot.utils import is_coroutine_callable

from ..types import RouteContext, RouteSpec


# NoneBot extends Pydantic's statically final FieldInfo through its Param extension point.
class _ContextParam(Param):  # type: ignore[misc]
    @classmethod
    def _check_param(cls, param, allow_types):
        if param.annotation is RouteContext:
            return cls()

    async def _solve(self, matcher, **kwargs):
        return matcher.context


def _uses_context(dependent: Dependent) -> bool:
    params = [field.field_info for field in dependent.params]
    return any(
        isinstance(param, _ContextParam) or (isinstance(param, DependParam) and _uses_context(param.dependent))
        for param in (*params, *dependent.parameterless)
    )


class RouteMatcher(Matcher):
    """A one-shot route-local handler chain. Business replies use native NoneBot send/finish."""

    spec: RouteSpec
    context: RouteContext
    with_context = False
    frozen = False
    HANDLER_PARAM_TYPES = (
        *Matcher.HANDLER_PARAM_TYPES,
        _ContextParam,
    )

    @classmethod
    def append_handler(cls, handler, parameterless=None):
        if cls.frozen:
            raise RuntimeError("Route registry is frozen")
        if any(h.call is handler for h in cls.handlers):
            raise ValueError(f"Duplicate handler: {cls.spec.route_id}")
        if not is_coroutine_callable(handler):
            raise TypeError("Route handlers must be async")
        parsed = Dependent.parse(call=handler, parameterless=parameterless, allow_types=cls.HANDLER_PARAM_TYPES)
        cls.with_context |= _uses_context(parsed)
        cls.handlers.append(parsed)
        return parsed

    async def execute(self, bot, event, context, stack, cache):
        self.context = context
        token = current_handler.set(None)
        try:
            await self.simple_run(bot, event, {}, stack=stack, dependency_cache=cache)
        except* (PausedException, RejectedException) as exc:
            raise RuntimeError("In-process continuation (got/receive/pause/reject) is not supported") from exc
        except* FinishedException:
            pass
        finally:
            current_handler.reset(token)


class RouteMatches:
    """A single dispatch owns per-candidate dependency stacks until the winner is handed off."""

    def __init__(self, bot):
        self.bot = bot
        self.matches: dict[tuple[type[RouteMatcher], int], tuple[RouteMatcher, dict] | None] = {}
        self.stacks: dict[tuple[type[RouteMatcher], int], AsyncExitStack] = {}

    async def get(self, binding, request):
        key = (binding, id(request.event))
        if key not in self.matches:
            request.ensure_prefix(self.bot)
            local = binding()
            local.state.update(request.state)
            cache = {}
            stack = AsyncExitStack()
            try:
                with local.ensure_context(self.bot, request.event):
                    matched = await binding.check_rule(self.bot, request.event, local.state, stack, cache)
            except BaseException:
                await stack.aclose()
                raise
            if matched:
                self.stacks[key] = stack
                self.matches[key] = (local, cache)
            else:
                await stack.aclose()
                self.matches[key] = None
        return self.matches[key]

    def take_stack(self, binding, event) -> AsyncExitStack:
        return self.stacks.pop((binding, id(event)))

    async def aclose(self) -> None:
        stacks = list(self.stacks.values())
        self.stacks.clear()
        error: BaseException | None = None
        for stack in reversed(stacks):
            try:
                await stack.aclose()
            except BaseException as exc:
                if error is None:
                    error = exc
        if error is not None:
            raise error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()
