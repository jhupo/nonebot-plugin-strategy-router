import inspect
import re
from collections.abc import Callable
from typing import cast

from nonebot.utils import resolve_dot_notation

from ..config import Config
from .base import Provider


def load_provider(config: Config) -> Provider:
    path = config.strategy_router_provider
    if not re.fullmatch(r"~?[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?::[A-Za-z_]\w*)?", path):
        raise ValueError("Expected module[:Class] or ~builtin")
    cls = resolve_dot_notation(path, default_attr="Provider", default_prefix=f"{__package__}.")
    if (
        not inspect.isclass(cls)
        or not issubclass(cls, Provider)
        or inspect.isabstract(cls)
        or not inspect.iscoroutinefunction(cls.decide)
    ):
        raise TypeError("Expected a concrete async Provider")
    inspect.signature(cls.decide).bind(None, state=None, options=None)
    if cls.__module__ in {f"{__package__}.openai", f"{__package__}.jev"}:
        return cast(Callable[[Config], Provider], cls)(config)
    return cls()
