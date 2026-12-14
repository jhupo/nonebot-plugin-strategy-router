"""Route-local NoneBot matchers, never registered as global event listeners."""

from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from importlib.util import find_spec
from inspect import iscoroutinefunction

from nonebot.adapters import Message, MessageSegment, MessageTemplate
from nonebot.consts import PREFIX_KEY
from nonebot.dependencies import Dependent, Param
from nonebot.exception import FinishedException
from nonebot.matcher import Matcher, current_handler, current_matcher
from nonebot.permission import Permission
from nonebot.plugin.on import get_matcher_source
from nonebot.rule import Rule, TrieRule
from nonebot.typing import T_PermissionChecker, T_RuleChecker, T_State
from nonebot.utils import generic_check_issubclass

from .types import RouteContext, RouteSpec

Handler = Callable[..., Awaitable]


class _ContextParam(Param):
    @classmethod
    def _check_param(cls, param, allow_types):
        if param.annotation is RouteContext or (
            param.annotation is param.empty and param.name == "ctx"
        ):
            return cls()

    async def _solve(self, matcher, **kwargs):
        return matcher.context


class _PayloadParam(Param):
    """Compatibility for the original positional message/notice argument."""

    @classmethod
    def _check_param(cls, param, allow_types):
        if generic_check_issubclass(param.annotation, Message) or (
            param.annotation is param.empty and param.kind == param.POSITIONAL_OR_KEYWORD
        ):
            return cls()

    async def _solve(self, event, **kwargs):
        return event.get_message() if event.get_type() == "message" else event


class _RouteHandler(Dependent):
    async def __call__(self, **kwargs):
        result = await super().__call__(**kwargs)
        if result is not None:
            # A returned business result terminates the chain just like finish().
            kwargs["matcher"]._stage(result)
            raise FinishedException


class RouteMatcher(Matcher):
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
        if not iscoroutinefunction(handler):
            raise TypeError("Route handlers must be async")
        parsed = _RouteHandler.parse(
            call=handler, parameterless=parameterless, allow_types=cls.HANDLER_PARAM_TYPES
        )
        if any(isinstance(p.field_info, _PayloadParam) for p in parsed.params[1:]):
            raise TypeError("Use EventMessage() for a non-leading message parameter")
        cls.with_context |= any(isinstance(p.field_info, _ContextParam) for p in parsed.params)
        cls.handlers.append(parsed)
        return parsed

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
        token = current_handler.set(None)
        try:
            await self.simple_run(bot, event, {}, stack=stack, dependency_cache=cache)
        except* FinishedException:
            pass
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
            # Host dispatch and restored prompts can bypass NoneBot's handle_event().
            if PREFIX_KEY not in request.state and (request.notice or request.event.get_message()):
                TrieRule.get_value(self.bot, request.event, request.state)
            local = binding()
            local.state.update(request.state)
            cache = {}
            with local.ensure_context(self.bot, request.event):
                matched = await binding.check_rule(
                    self.bot, request.event, local.state, self.stack, cache
                )
            self.matches[key] = (local, cache) if matched else None
        return self.matches[key]


class RouteRegistry:
    def __init__(self):
        self._routes: dict[str, type[RouteMatcher]] = {}
        self.frozen = False

    def add(
        self, spec: RouteSpec, *, rule=None, permission=None, state=None, source=None, handlers=None
    ):
        if self.frozen:
            raise RuntimeError("Route registry is frozen")
        if spec.route_id in self._routes:
            raise ValueError(f"Duplicate route: {spec.route_id}")
        # Matcher.new() would also subscribe the route to every incoming event.
        route = type(
            "RouteMatcher",
            (RouteMatcher,),
            {
                "spec": spec,
                "handlers": [],
                "rule": Rule() & rule,
                "permission": Permission() | permission,
                "_default_state": state or {},
                "_source": source,
            },
        )
        for handler in handlers or ():
            route.append_handler(handler)
        self._routes[spec.route_id] = route
        return route

    def declare(self, spec: RouteSpec, handler: Handler):
        existing = self.get(spec.route_id)
        if existing and existing.spec == spec and any(h.call is handler for h in existing.handlers):
            return handler
        self.add(spec, handlers=[handler])
        return handler

    def freeze(self):
        missing = [key for key, route in self._routes.items() if not route.handlers]
        if missing:
            raise ValueError(f"Unbound routes: {sorted(missing)}")
        for route in self._routes.values():
            for dependency in route.spec.requires:
                if find_spec(dependency) is None:
                    raise ValueError(f"{route.spec.route_id}: missing {dependency}")
        for route in self._routes.values():
            route.frozen = True
        self.frozen = True

    def get(self, key: str):
        return self._routes.get(key)

    def snapshot(self):
        return tuple(self._routes[k] for k in sorted(self._routes))


registry = RouteRegistry()


def declare(spec: RouteSpec, handler: Handler):
    return registry.declare(spec, handler)


def _validate_command(spec, cmd, aliases, reserved, kwargs):
    if "message" not in spec.event_types:
        raise ValueError("Only message routes can declare commands")
    if aliases is not None and not isinstance(aliases, (set, frozenset)):
        raise TypeError("Expected a set of command aliases")
    for name in (cmd, *(aliases or ())):
        parts = (name,) if isinstance(name, str) else name
        if (
            not isinstance(parts, tuple)
            or not parts
            or not all(isinstance(part, str) and part.strip() for part in parts)
        ):
            raise ValueError("Expected a non-empty command or alias")
        if parts[0].split(maxsplit=1)[0] == reserved:
            raise ValueError("The router control command is reserved")
    if unknown := kwargs.keys() - {"priority", "block", "temp", "expire_time"}:
        raise TypeError(f"Unknown command options: {sorted(unknown)}")


def on_route(
    route_id: str,
    description: str,
    *,
    permission_node: str,
    rule: Rule | T_RuleChecker | None = None,
    permission: Permission | T_PermissionChecker | None = None,
    handlers: list[Handler] | None = None,
    state: T_State | None = None,
    cmd: str | tuple[str, ...] | None = None,
    aliases: set[str | tuple[str, ...]] | None = None,
    force_whitespace: str | bool | None = None,
    _depth: int = 0,
    **kwargs,
) -> type[RouteMatcher]:
    """Declare a local route and, only if requested, an independent native command."""
    from .config import plugin_config

    options = {key: kwargs.pop(key) for key in tuple(kwargs) if key in RouteSpec.model_fields}
    spec = RouteSpec(
        route_id=route_id, description=description, permission_node=permission_node, **options
    )
    if cmd is None and (aliases is not None or force_whitespace is not None or kwargs):
        raise TypeError("Command options require cmd; check the route option names")
    bind = (
        cmd is not None
        and plugin_config.strategy_router_enabled
        and plugin_config.strategy_router_entry != "api_only"
    )
    if cmd is not None:
        _validate_command(spec, cmd, aliases, plugin_config.strategy_router_command, kwargs)
    if bind:
        from .commands.direct import bind_command, check_prefixes

        check_prefixes(cmd, aliases)
    route = registry.add(
        spec,
        rule=rule,
        permission=permission,
        state=state,
        handlers=handlers,
        source=get_matcher_source(_depth + 1),
    )
    if bind:
        bind_command(
            route,
            cmd,
            rule,
            aliases,
            force_whitespace,
            _depth + 1,
            permission=permission,
            state=state,
            **kwargs,
        )
    return route
