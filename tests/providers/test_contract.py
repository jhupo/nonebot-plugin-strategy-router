import pytest
from fakes import RulesProvider

from nonebot_plugin_strategy_router import ProviderError, RouteDecision


@pytest.mark.parametrize("mode", ["unknown", "no_match", "ambiguous", "bad", "retry", "permanent"])
async def test_decisions(mode, make, event, bot):
    class Stub(RulesProvider):
        async def decide(self, *, state, options):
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
                raise ProviderError("bad", retryable=mode == "retry", retry_after=0.01)
            return RouteDecision.matched("c1")

    seen = []

    async def handler(message):
        seen.append(message)
        return "ok"

    r = make(("route", handler), provider=Stub())
    result = await r.dispatch(bot, event())
    assert len(seen) == int(mode == "retry")
    assert len(r.provider.calls) == 1 + int(mode == "retry")
    assert result.status == {"retry": "done", "no_match": "no_match", "ambiguous": "ambiguous"}.get(
        mode, "provider_error"
    )
