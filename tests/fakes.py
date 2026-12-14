from nonebot_plugin_strategy_router import Provider as Base
from nonebot_plugin_strategy_router import RouteDecision


class RulesProvider(Base):
    def __init__(self):
        self.calls = []

    async def decide(self, *, state, options):
        self.calls.append((state, options))
        for key, option in options.items():
            if option.description in state.text and not option.continuation:
                return RouteDecision.matched(key)
        return RouteDecision.matched(next(iter(options)))


Provider = RulesProvider
