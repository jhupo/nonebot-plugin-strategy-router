"""An offline Provider for route_demo.py. No network or credentials required."""

from nonebot_plugin_strategy_router import Provider as BaseProvider
from nonebot_plugin_strategy_router import RouteDecision

DESCRIPTIONS = {"echo": "Echo the original message", "report": "Count report attachments"}


class Provider(BaseProvider):
    async def decide(self, *, state, options):
        keyword = state.text.casefold().partition(" ")[0]
        for key, option in options.items():
            if option.description == DESCRIPTIONS.get(keyword):
                return RouteDecision.matched(key)
        return RouteDecision.no_match()
