"""NoneBot2 strategy router: bind handlers locally, classify only when required."""

from nonebot import require
from nonebot.plugin import PluginMetadata

for dependency in (
    "nonebot_plugin_alconna",
    "nonebot_plugin_uninfo",
    "nonebot_plugin_orm",
    "uniperm",
):
    require(dependency)

from .config import Config, plugin_config
from .errors import ProviderError
from .i18n import command_name, msg
from .lifecycle import install
from .matcher import RouteMatcher, declare, on_route
from .providers import Provider
from .router import dispatch, list_routes
from .types import (
    RouteContext,
    RouteDecision,
    RouteInput,
    RouteOption,
    RouteResult,
    RouteSpec,
    RouteState,
    TurnResult,
)

__plugin_meta__ = PluginMetadata(
    name=msg.plugin.name(),
    description=msg.plugin.description(),
    usage=msg.plugin.usage(command=command_name()),
    type="library",
    config=Config,
    homepage="https://github.com/jhupo/nonebot-plugin-strategy-router",
    supported_adapters=None,
)

__all__ = [
    "Config",
    "Provider",
    "ProviderError",
    "RouteMatcher",
    "RouteSpec",
    "RouteContext",
    "RouteDecision",
    "RouteInput",
    "RouteOption",
    "RouteResult",
    "RouteState",
    "TurnResult",
    "declare",
    "dispatch",
    "list_routes",
    "on_route",
]

install(plugin_config)
