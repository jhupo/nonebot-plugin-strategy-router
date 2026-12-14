from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.util import find_spec
from inspect import iscoroutinefunction, signature

from .types import RouteSpec

Handler = Callable[..., Awaitable]


@dataclass(frozen=True, slots=True)
class Binding:
    spec: RouteSpec
    handler: Handler
    with_context: bool

    @classmethod
    def create(cls, spec: RouteSpec, fn: Handler):
        if not iscoroutinefunction(fn):
            raise TypeError("Route handlers must be async")
        sig = signature(fn)
        ctx = "ctx" in sig.parameters
        sig.bind(object(), **({"ctx": object()} if ctx else {}))
        return cls(spec, fn, ctx)


class RouteRegistry:
    def __init__(self):
        self._specs: dict[str, RouteSpec] = {}
        self._bindings: dict[str, Binding] = {}
        self.frozen = False

    def add(self, spec: RouteSpec):
        if self.frozen:
            raise RuntimeError("Route registry is frozen")
        if spec.route_id in self._specs:
            raise ValueError(f"Duplicate route: {spec.route_id}")
        self._specs[spec.route_id] = spec

    def declare(self, spec: RouteSpec, handler: Handler):
        existing = self.get(spec.route_id)
        if existing and existing.spec == spec and existing.handler is handler:
            return handler
        binding = Binding.create(spec, handler)
        self.add(spec)
        self._bindings[spec.route_id] = binding
        return handler

    def bind(self, spec: RouteSpec, fn: Handler):
        key = spec.route_id
        if self.frozen or key in self._bindings or self._specs.get(key) != spec:
            raise ValueError(f"Cannot bind {key}")
        self._bindings[key] = Binding.create(spec, fn)
        return fn

    def freeze(self):
        missing = self._specs.keys() - self._bindings.keys()
        if missing:
            raise ValueError(f"Unbound routes: {sorted(missing)}")
        for spec in self._specs.values():
            for dependency in spec.requires:
                if find_spec(dependency) is None:
                    raise ValueError(f"{spec.route_id}: missing {dependency}")
        self.frozen = True

    def get(self, key: str):
        return self._bindings.get(key)

    def snapshot(self):
        return tuple(self._bindings[k] for k in sorted(self._bindings))


registry = RouteRegistry()


def declare(spec: RouteSpec, handler: Handler):
    return registry.declare(spec, handler)


class RouteMatcher:
    def __init__(self, spec: RouteSpec):
        self.spec = spec
        registry.add(spec)

    def handle(self):
        def bind(fn: Handler):
            return registry.bind(self.spec, fn)

        return bind


def on_route(route_id: str, description: str, *, permission_node: str, **kwargs) -> RouteMatcher:
    return RouteMatcher(
        RouteSpec(
            route_id=route_id, description=description, permission_node=permission_node, **kwargs
        )
    )
