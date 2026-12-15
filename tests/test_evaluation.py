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
        for key, s in json.loads((Path(__file__).parent / "fixtures/keywords_zh.json").read_text("utf-8")).items()
    ]
    r = make(*routes, provider=Offline())
    for line in (Path(__file__).parent / "fixtures/routing_zh.jsonl").read_text("utf-8-sig").splitlines():
        case = json.loads(line)
        res = await r.dispatch(bot, event(case["text"]))
        assert res.route_id == case["route"]


def test_multiturn_evaluation_contract():
    from evaluate import cases

    from nonebot_plugin_strategy_router import RouteInput

    actions = set()
    for state, options, wanted in cases():
        assert wanted in options or wanted in {"ambiguous", "no_match"}
        actions.add(wanted.split(":")[-1])
        request = RouteInput(state=state, options=options)
        assert RouteInput.model_validate_json(request.model_dump_json()) == request
    assert actions == {"continue", "new", "resume", "ambiguous", "no_match"}
