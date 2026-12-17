"""An offline Extension for route_demo.py. No network or credentials required."""

from nonebot_plugin_strategy_router import Extension as BaseExtension
from nonebot_plugin_strategy_router import RouteDecision

DESCRIPTIONS = {"echo": "Echo the original message", "report": "Count report attachments"}


class LocalExtension(BaseExtension):
    async def select(self, request):
        state, options = request.state, request.candidates
        keyword = state.text.casefold().partition(" ")[0]
        for key, option in options.items():
            if option.description == DESCRIPTIONS.get(keyword):
                return RouteDecision.matched(key)
        return RouteDecision.no_match()


__extension__ = LocalExtension
