"""Public declaration API for route-local matchers and native handlers."""

from collections.abc import Collection
from typing import Literal

from nonebot.permission import Permission
from nonebot.plugin.on import get_matcher_source
from nonebot.rule import Rule
from nonebot.typing import T_Handler, T_PermissionChecker, T_RuleChecker, T_State

from ..types import EventType, RouteSpec
from ._registry import RouteRegistry
from .handler import RouteMatcher, RouteMatches

__all__ = ["RouteMatcher", "RouteMatches", "RouteRegistry", "on_route", "registry"]

registry = RouteRegistry()


def on_route(
    route_id: str,
    description: str,
    rule: Rule | T_RuleChecker | None = None,
    permission: Permission | T_PermissionChecker | None = None,
    *,
    shareable: bool = False,
    version: str = "1",
    timeout: float = 60,
    handlers: list[T_Handler] | None = None,
    state: T_State | None = None,
    affinity: Literal["none", "prefer", "sticky"] = "prefer",
    context_scope: Literal["none", "task", "local"] = "task",
    accepts: Collection[str] = ("text",),
    event_types: Collection[EventType] = ("message",),
    _depth: int = 0,
) -> type[RouteMatcher]:
    spec = RouteSpec(
        route_id=route_id,
        description=description,
        shareable=shareable,
        version=version,
        timeout=timeout,
        affinity=affinity,
        context_scope=context_scope,
        accepts=frozenset(accepts),
        event_types=frozenset(event_types),
    )
    return registry.add(
        spec, rule=rule, permission=permission, state=state, handlers=handlers, source=get_matcher_source(_depth + 1)
    )
