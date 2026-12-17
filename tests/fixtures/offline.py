from nonebot_plugin_strategy_router import Extension as Base
from nonebot_plugin_strategy_router import RouteDecision


class OfflineExtension(Base):
    def __init__(self):
        self.started = self.closed = 0

    async def on_startup(self):
        self.started += 1

    async def on_shutdown(self):
        self.closed += 1

    async def select(self, request):
        _state, options = request.state, request.candidates
        return RouteDecision.matched(next(iter(options)))


__extension__ = OfflineExtension
