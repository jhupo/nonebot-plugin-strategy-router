"""NoneBot2 strategy router: bind handlers locally, classify only when required."""

from nonebot import get_driver, logger, require
from nonebot.plugin import PluginMetadata

for dependency in (
    "nonebot_plugin_alconna",
    "nonebot_plugin_uninfo",
    "nonebot_plugin_orm",
    "uniperm",
):
    require(dependency)

from . import lifecycle
from .config import Config, plugin_config
from .errors import ProviderError
from .events.permission import declare_nodes
from .i18n import command_name, msg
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

declare_nodes()
if not plugin_config.strategy_router_enabled:
    logger.info("strategy-router disabled")
else:
    if plugin_config.strategy_router_entry != "api_only":
        from . import commands

        commands.setup(plugin_config)
    if plugin_config.strategy_router_entry == "mention":
        from .events import messages

        messages.setup(plugin_config)

    driver = get_driver()
    driver.on_startup(lifecycle.startup)
    driver.on_shutdown(lifecycle.shutdown)
