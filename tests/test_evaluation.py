import json
from pathlib import Path

from nonebot_plugin_strategy_router import Provider, RouteDecision


async def test_replay(make, event, bot):
    class Offline(Provider):
        async def decide(self, *, state, options):
            for k, v in options.items():
                if v.description in state.text:
                    return RouteDecision.matched(k)
            return RouteDecision.no_match()

    async def answer(message):
        return "ok"

    routes = [
        ({"route_id": key, "description": s}, answer)
        for key, s in json.loads(
            (Path(__file__).parent / "fixtures/keywords_zh.json").read_text("utf-8")
        ).items()
    ]
    r = make(*routes, provider=Offline())
    for line in (
        (Path(__file__).parent / "fixtures/routing_zh.jsonl").read_text("utf-8-sig").splitlines()
    ):
        case = json.loads(line)
        res = await r.dispatch(bot, event(case["text"]))
        assert res.route_id == case["route"]
