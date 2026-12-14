from nonebot_plugin_strategy_router import Provider as Base
from nonebot_plugin_strategy_router import RouteDecision


class Provider(Base):
    def __init__(self):
        self.started = self.closed = 0

    async def startup(self):
        self.started += 1

    async def aclose(self):
        self.closed += 1

    async def decide(self, *, state, options):
        return RouteDecision.matched(next(iter(options)))
