from abc import ABC, abstractmethod
from contextvars import ContextVar
from inspect import isabstract, isclass, iscoroutinefunction

from nonebot.utils import resolve_dot_notation

from .batch import BatchDecision, BatchRequest
from .types import RouteDecision, RouteRequest

before_request = ContextVar("before_request", default=None)


class Extension(ABC):
    supports_images = False

    @abstractmethod
    async def select(self, request: RouteRequest) -> RouteDecision: ...

    async def on_startup(self) -> None:
        return None

    async def on_shutdown(self) -> None:
        return None


class BatchExtension(Extension):
    @abstractmethod
    async def select_batch(self, request: BatchRequest) -> BatchDecision: ...


def load_extension(path: str) -> Extension:
    if path.startswith("@"):
        path = f"{__package__}.builtins.extensions.{path[1:]}"
    cls = resolve_dot_notation(path, default_attr="__extension__")
    if not isclass(cls) or not issubclass(cls, Extension) or isabstract(cls) or not iscoroutinefunction(cls.select):
        raise TypeError(f"Invalid routing extension: {path}")
    return cls()
