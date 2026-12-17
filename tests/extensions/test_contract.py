from typing import Annotated

import pytest
from fakes import RulesExtension
from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import ExtensionError, RouteDecision


@pytest.mark.parametrize("mode", ["unknown", "no_match", "ambiguous", "bad", "retry", "permanent"])
async def test_decisions(mode, make, event, bot):
    class Stub(RulesExtension):
        async def select(self, request):
            state, _options = request.state, request.candidates
            self.calls.append(state)
            if mode == "bad":
                return "c1"
            if mode == "no_match":
                return RouteDecision.no_match()
            if mode == "ambiguous":
                return RouteDecision.ambiguous()
            if mode == "unknown":
                return RouteDecision.matched("other")
            if len(self.calls) == 1:
                raise ExtensionError("bad", retryable=mode == "retry", retry_after=0.01)
            return RouteDecision.matched("c1")

    seen = []

    async def handler(message: Annotated[Message, EventMessage()]):
        seen.append(message)
        return "ok"

    r = make(("route", handler), provider=Stub())
    result = await r.dispatch(bot, event())
    assert not seen
    assert len(r.extension.calls) == 1
    assert result.status == {"retry": "extension_error", "no_match": "no_match", "ambiguous": "ambiguous"}.get(
        mode, "extension_error"
    )
