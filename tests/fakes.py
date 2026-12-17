from nonebot_plugin_strategy_router import Extension as Base
from nonebot_plugin_strategy_router import RouteDecision


class RulesExtension(Base):
    def __init__(self):
        self.calls = []

    async def select(self, request):
        state, options = request.state, request.candidates
        self.calls.append((state, options))
        for key, option in options.items():
            if option.description in state.text and option.action != "continue":
                return RouteDecision.matched(key)
        return RouteDecision.matched(next(iter(options)))


__extension__ = RulesExtension
