"""Route-local NoneBot matchers, never registered as global event listeners."""

from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from typing import NoReturn

from nonebot.adapters import Message, MessageSegment, MessageTemplate
from nonebot.dependencies import Dependent, Param
from nonebot.exception import FinishedException, SkippedException
from nonebot.matcher import Matcher, current_handler, current_matcher
from nonebot.params import DependParam
from nonebot.utils import generic_check_issubclass, is_coroutine_callable

from ..types import RouteContext, RouteSpec

Handler = Callable[..., Awaitable[object]]


# NoneBot extends Pydantic's statically final FieldInfo through its Param extension point.
class _ContextParam(Param):  # type: ignore[misc]
    @classmethod
    def _check_param(cls, param, allow_types):
        if param.annotation is RouteContext or (param.annotation is param.empty and param.name == "ctx"):
            return cls()

    async def _solve(self, matcher, **kwargs):
        return matcher.context


class _PayloadParam(Param):  # type: ignore[misc]
    """Compatibility for the original positional message/notice argument."""

    @classmethod
    def _check_param(cls, param, allow_types):
        if generic_check_issubclass(param.annotation, Message) or (
            param.annotation is param.empty and param.kind == param.POSITIONAL_OR_KEYWORD
        ):
            return cls()

    async def _solve(self, event, **kwargs):
        return event.get_message() if event.get_type() == "message" else event


def _uses_context(dependent: Dependent) -> bool:
    params = [field.field_info for field in dependent.params]
    return any(
        isinstance(param, _ContextParam) or (isinstance(param, DependParam) and _uses_context(param.dependent))
        for param in (*params, *dependent.parameterless)
    )


class _RouteHandler(Dependent):
    async def __call__(self, **kwargs):
        matcher = kwargs["matcher"]
        previous = matcher.result
        try:
            result = await super().__call__(**kwargs)
        except* SkippedException:
            # Only discard a reply staged by this handler or its dependencies.
            matcher.result = previous
            raise
        matcher.handled = True
        if result is not None:
            # A returned business result terminates the chain just like finish().
            matcher._stage(result)
            raise FinishedException


class RouteMatcher(Matcher):
    """A task-local handler chain. It never owns a global conversation listener."""

    command_matcher: type[Matcher] | None = None
    spec: RouteSpec
    context: RouteContext
    with_context = False
    frozen = False
    HANDLER_PARAM_TYPES = (*Matcher.HANDLER_PARAM_TYPES, _ContextParam, _PayloadParam)

    @classmethod
    def append_handler(cls, handler, parameterless=None):
        if cls.frozen:
            raise RuntimeError("Route registry is frozen")
        if any(h.call is handler for h in cls.handlers):
            raise ValueError(f"Duplicate handler: {cls.spec.route_id}")
        if not is_coroutine_callable(handler):
            raise TypeError("Route handlers must be async")
        parsed = _RouteHandler.parse(call=handler, parameterless=parameterless, allow_types=cls.HANDLER_PARAM_TYPES)
        if any(isinstance(p.field_info, _PayloadParam) for p in parsed.params[1:]):
            raise TypeError("Use EventMessage() for a non-leading message parameter")
        cls.with_context |= _uses_context(parsed)
        cls.handlers.append(parsed)
        return parsed

    @classmethod
    def got(cls, *args, **kwargs) -> NoReturn:
        raise NotImplementedError("RouteMatcher.got cannot persist a native matcher; use RouteResult with need_input")

    @classmethod
    def receive(cls, *args, **kwargs) -> NoReturn:
        raise NotImplementedError(
            "RouteMatcher.receive cannot install a global listener; use RouteResult with need_input"
        )

    @classmethod
    async def pause(cls, *args, **kwargs) -> NoReturn:
        raise NotImplementedError("RouteMatcher cannot suspend a native handler; use RouteResult with need_input")

    reject = reject_arg = reject_receive = pause

    def _stage(self, result):
        if self.result is not None:
            raise RuntimeError("Only one managed reply is supported per turn")
        self.result = result

    @classmethod
    async def send(cls, message, **kwargs):
        """Defer delivery until after authorization, cancellation and commit checks."""
        matcher = current_matcher.get()
        if not isinstance(matcher, cls) or kwargs:
            raise TypeError("Expected an active route and a reply without adapter options")
        if isinstance(message, MessageTemplate):
            message = message.format(**matcher.state)
        if isinstance(message, MessageSegment):
            message = message.get_message_class()(message)
        matcher._stage(message)

    async def execute(self, bot, event, context, stack, cache):
        self.context = context
        self.result = None
        self.handled = False
        token = current_handler.set(None)
        try:
            await self.simple_run(bot, event, {}, stack=stack, dependency_cache=cache)
        except* FinishedException:
            self.handled = True
        finally:
            current_handler.reset(token)
        return self.result


class RouteMatches:
    """A single dispatch owns the candidates, their state, and dependency lifetimes."""

    def __init__(self, bot):
        self.bot = bot
        self.stack = AsyncExitStack()
        self.matches = {}

    async def get(self, binding, request):
        key = (binding, id(request.event))
        if key not in self.matches:
            request.ensure_prefix(self.bot)
            local = binding()
            local.state.update(request.state)
            cache = {}
            with local.ensure_context(self.bot, request.event):
                matched = await binding.check_rule(self.bot, request.event, local.state, self.stack, cache)
            self.matches[key] = (local, cache) if matched else None
        return self.matches[key]
