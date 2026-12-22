import json
from pathlib import Path
from typing import Annotated

from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import Extension, RouteDecision


async def test_replay(make, event, bot):
    class Offline(Extension):
        async def select(self, request):
            state, options = request.state, request.candidates
            for k, v in options.items():
                if v.description in state.text:
                    return RouteDecision.matched(k)
            return RouteDecision.no_match()

    async def answer(message: Annotated[Message, EventMessage()]):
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

    from nonebot_plugin_strategy_router import RouteRequest

    actions = set()
    for state, options, wanted in cases():
        assert wanted in options or wanted in {"ambiguous", "no_match"}
        actions.add(wanted.split(":")[-1])
        request = RouteRequest(state=state, candidates=options)
        assert RouteRequest.model_validate_json(request.model_dump_json()) == request
    assert actions == {"continue", "new", "ambiguous", "no_match"}


def test_image_samples():
    from evaluate import image_cases

    from nonebot_plugin_strategy_router import RouteRequest

    for state, options, wanted, images in image_cases():
        request = RouteRequest(state=state, candidates=options, images=images)
        assert wanted == "no_match" or wanted in request.candidates
        assert request.images[0][1].startswith(b"\x89PNG\r\n\x1a\n")


def test_batch_evaluation_contract():
    from evaluate import batch_cases

    from nonebot_plugin_strategy_router import BatchDecision

    cases = list(batch_cases())
    assert len(cases) == 8
    for _, request, labels, (groups, ignored, pending) in cases:
        selections = []
        for ids, skill in groups:
            anchor = next(m for m in request.messages if m.id == ids[-1])
            key = next(k for k in anchor.options if labels[k] == skill)
            selections.append(dict(messages=list(ids), anchor=anchor.id, key=key))
        BatchDecision(selections=selections, ignored=list(ignored), deferred=list(pending)).validate_partition(request)
