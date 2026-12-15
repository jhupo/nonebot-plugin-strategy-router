"""Public declaration API for route-local matchers and optional native commands."""

from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Literal

from nonebot.permission import Permission
from nonebot.plugin.on import get_matcher_source
from nonebot.rule import Rule
from nonebot.typing import T_PermissionChecker, T_RuleChecker, T_State
from pydantic import BaseModel

from ..config import plugin_config
from ..types import DEFAULT_EVENT_TYPES, EventType, RouteSpec
from ._registry import RouteRegistry
from .handler import Handler, RouteMatcher, RouteMatches

__all__ = ["RouteMatcher", "RouteMatches", "RouteRegistry", "declare", "on_route", "registry"]

registry = RouteRegistry()


def declare(spec: RouteSpec, handler: Handler) -> Handler:
    return registry.declare(spec, handler)


def _validate_command(spec, cmd, aliases, reserved):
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


def on_route(
    route_id: str,
    description: str,
    *,
    permission_node: str,
    rule: Rule | T_RuleChecker | None = None,
    permission: Permission | T_PermissionChecker | None = None,
    handlers: list[Handler] | None = None,
    state: T_State | None = None,
    when_to_use: str = "",
    when_not_to_use: str = "",
    affinity: Literal["none", "prefer", "sticky"] = "prefer",
    context_scope: Literal["none", "task", "local"] = "task",
    event_types: Collection[EventType] = DEFAULT_EVENT_TYPES,
    accepts: Collection[str] = ("text",),
    private_only: bool = False,
    max_bytes: int | None = None,
    formats: Collection[str] = (),
    timeout: float = 60,
    requires: Collection[str] = (),
    revision: str = "1",
    resume_version: str = "1",
    effect: Literal["read", "write"] = "read",
    input_schema: type[BaseModel] | None = None,
    result_schema: type[BaseModel] | None = None,
    cmd: str | tuple[str, ...] | None = None,
    aliases: set[str | tuple[str, ...]] | None = None,
    force_whitespace: str | bool | None = None,
    priority: int | None = None,
    block: bool | None = None,
    temp: bool | None = None,
    expire_time: datetime | timedelta | None = None,
    _depth: int = 0,
) -> type[RouteMatcher]:
    """Declare a local route and optionally a separate native command.

    Natural messages are classified only among permitted routes matching the rule.
    The selected chain receives the native event. Use handle(), send() or finish();
    return RouteResult for explicit task transitions. A command bypasses classification
    and task history. Its priority, propagation and expiration never affect routing.
    """
    spec = RouteSpec.model_validate(
        {
            "route_id": route_id,
            "description": description,
            "permission_node": permission_node,
            "when_to_use": when_to_use,
            "when_not_to_use": when_not_to_use,
            "affinity": affinity,
            "context_scope": context_scope,
            "event_types": event_types,
            "accepts": accepts,
            "private_only": private_only,
            "max_bytes": max_bytes,
            "formats": formats,
            "timeout": timeout,
            "requires": requires,
            "revision": revision,
            "resume_version": resume_version,
            "effect": effect,
            "input_schema": input_schema,
            "result_schema": result_schema,
        }
    )
    if cmd is None and any(x is not None for x in (aliases, force_whitespace, priority, block, temp, expire_time)):
        raise TypeError("Command options require cmd")
    if cmd is not None:
        _validate_command(spec, cmd, aliases, plugin_config.strategy_router_command)
        if priority is not None and type(priority) is not int:
            raise TypeError("priority must be an integer")
        if any(x is not None and not isinstance(x, bool) for x in (block, temp)):
            raise TypeError("block and temp must be booleans")
        if expire_time is not None and not isinstance(expire_time, (datetime, timedelta)):
            raise TypeError("expire_time must be a datetime or timedelta")
        if force_whitespace is not None and not isinstance(force_whitespace, (str, bool)):
            raise TypeError("force_whitespace must be a string or boolean")
    route = registry.add(
        spec,
        rule=rule,
        permission=permission,
        state=state,
        handlers=handlers,
        source=get_matcher_source(_depth + 1),
    )
    if cmd is not None and plugin_config.strategy_router_enabled and plugin_config.strategy_router_entry != "api_only":
        try:
            from ..commands.direct import bind_command

            route.command_matcher = bind_command(
                route,
                cmd,
                rule,
                aliases,
                force_whitespace,
                _depth + 1,
                permission=permission,
                state=state,
                priority=1 if priority is None else priority,
                block=False if block is None else block,
                temp=False if temp is None else temp,
                expire_time=expire_time,
            )
        except Exception:
            registry.rollback(route)
            raise
    return route
