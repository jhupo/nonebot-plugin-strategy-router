"""NoneBot2 strategy router: bind handlers locally, classify only when required."""

from nonebot import get_driver, load_all_plugins, require
from nonebot.plugin import PluginMetadata, get_plugin_by_module_name

for dependency in (
    "nonebot_plugin_alconna",
    "nonebot_plugin_uninfo",
    "nonebot_plugin_orm",
):
    require(dependency)

from . import lifecycle
from .batch import BatchAttachment, BatchCandidate, BatchDecision, BatchMessage, BatchRequest, BatchSelection
from .config import Config, plugin_config
from .errors import ExtensionError
from .extension import BatchExtension, Extension, load_extension
from .i18n import msg
from .matcher import RouteMatcher, on_route
from .router import (
    cancel_pending,
    dispatch,
    forget_history,
    invalidate_message,
    list_routes,
    pending_choice,
)
from .types import (
    DispatchResult,
    RouteCandidate,
    RouteContext,
    RouteDecision,
    RouteMessage,
    RouteRequest,
    RouteSpec,
    RouteState,
    RouteTurn,
)

__plugin_meta__ = PluginMetadata(
    name=msg.plugin.name(),
    description=msg.plugin.description(),
    usage=msg.plugin.usage(),
    type="library",
    config=Config,
    homepage="https://github.com/jhupo/nonebot-plugin-strategy-router",
    supported_adapters=None,
)

__all__ = [
    "Config",
    "load_extension",
    "load_builtin_plugin",
    "load_builtin_plugins",
    "forget_history",
    "cancel_pending",
    "invalidate_message",
    "pending_choice",
    "BatchAttachment",
    "BatchMessage",
    "BatchCandidate",
    "BatchDecision",
    "BatchRequest",
    "BatchSelection",
    "BatchExtension",
    "RouteMessage",
    "Extension",
    "ExtensionError",
    "RouteMatcher",
    "RouteSpec",
    "RouteContext",
    "RouteDecision",
    "RouteRequest",
    "RouteCandidate",
    "RouteState",
    "RouteTurn",
    "DispatchResult",
    "dispatch",
    "list_routes",
    "on_route",
]


def load_builtin_plugin(name: str):
    return next(iter(load_builtin_plugins(name)), None)


def load_builtin_plugins(*names: str):
    unknown = set(names) - {"message", "help", "manage"}
    if unknown:
        raise ValueError(f"Unknown builtin plugins: {sorted(unknown)}")
    if not plugin_config.strategy_router_enabled:
        return set()
    paths = {f"{__package__}.builtins.plugins.{name}" for name in names}
    loaded = {p for path in paths if (p := get_plugin_by_module_name(path)) and p.module_name == path}
    missing = paths - {p.module_name for p in loaded}
    if missing:
        loaded.update(load_all_plugins(missing, []))
    if paths - {p.module_name for p in loaded}:
        raise RuntimeError("Cannot load configured router plugins")
    return loaded


if plugin_config.strategy_router_enabled:
    load_builtin_plugins(*plugin_config.strategy_router_builtin_plugins)
    driver = get_driver()
    driver.on_startup(lifecycle.startup)
    driver.on_shutdown(lifecycle.shutdown)
