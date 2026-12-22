"""Own local route classes and freeze them before the first dispatch."""

from nonebot.permission import Permission
from nonebot.rule import Rule

from ..types import RouteSpec
from .handler import RouteMatcher


class RouteRegistry:
    def __init__(self) -> None:
        self._routes: dict[str, type[RouteMatcher]] = {}
        self.frozen = False

    def add(
        self, spec: RouteSpec, *, rule=None, permission=None, state=None, source=None, handlers=None
    ) -> type[RouteMatcher]:
        if self.frozen:
            raise RuntimeError("Route registry is frozen")
        if spec.route_id in self._routes:
            raise ValueError(f"Duplicate route: {spec.route_id}")
        if state is not None and not isinstance(state, dict):
            raise TypeError("Route state must be a dictionary")
        # Matcher.new() would also subscribe the route to every incoming event.
        route: type[RouteMatcher] = type(
            "RouteMatcher",
            (RouteMatcher,),
            {
                "spec": spec,
                "type": next(iter(spec.event_types)) if len(spec.event_types) == 1 else "",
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

    def freeze(self) -> None:
        missing = [key for key, route in self._routes.items() if not route.handlers]
        if missing:
            raise ValueError(f"Unbound routes: {sorted(missing)}")
        missing_context = [key for key, route in self._routes.items() if route.spec.batch and not route.with_context]
        if missing_context:
            raise ValueError(f"Batch routes require RouteContext: {sorted(missing_context)}")
        for route in self._routes.values():
            route.frozen = True
        self.frozen = True

    def get(self, key: str) -> type[RouteMatcher] | None:
        return self._routes.get(key)

    def snapshot(self) -> tuple[type[RouteMatcher], ...]:
        return tuple(self._routes[k] for k in sorted(self._routes))
