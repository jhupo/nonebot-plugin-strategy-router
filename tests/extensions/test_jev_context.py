import json

import httpx2 as httpx
import pytest

from nonebot_plugin_strategy_router import Config, ExtensionError, RouteCandidate, RouteRequest, RouteState
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension


async def test_intent_is_independent_and_retry_is_local():
    calls = []

    def reply(req):
        data = json.loads(req.content)
        calls.append(data)
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After": "0"})
        answers = {"fits": {"type": "noul", "noul": 0.99}}
        if "route" in data["questions"]:
            keys = list(data["questions"]["route"]["criteria"])
            answers["route"] = {
                "type": "choice",
                "confidence": 0.99,
                "choice": keys[0],
                "probabilities": {k: float(i == 0) for i, k in enumerate(keys)},
            }
        return httpx.Response(200, json={"model": "test", "usage": {}, "answers": answers})

    ext = JevExtension(
        Config(strategy_router_extension="@jev", strategy_router_key="test"), transport=httpx.MockTransport(reply)
    )
    try:
        new = RouteCandidate(group="g2", description="forecast")
        old = RouteCandidate(group="g2", description="forecast", action="continue")
        extra = RouteCandidate(group="g1", description="sales", action="resume", summary="secret")
        for i, choices in enumerate([{"c1": new, "c2": old}, {"c1": extra, "c2": old, "c3": new}]):
            result = await ext.select(
                RouteRequest(state=RouteState(text="tomorrow", summary=f"private{i}"), candidates=choices)
            )
            assert result.key == "c2"
        assert len(calls) == 5 and calls[0] == calls[3] and calls[1] == calls[2]
        assert "private" not in calls[0]["state"] and "secret" not in calls[3]["state"]
        assert "private1" in calls[-1]["state"] and "secret" not in calls[-1]["state"]
    finally:
        await ext.on_shutdown()


async def test_both_stages_share_one_retry():
    calls = []

    def reply(req):
        calls.append(req.content)
        if len(calls) == 2:
            return httpx.Response(
                200, json={"model": "test", "usage": {}, "answers": {"fits": {"type": "noul", "noul": 0.99}}}
            )
        return httpx.Response(429, headers={"Retry-After": "0"})

    ext = JevExtension(
        Config(strategy_router_extension="@jev", strategy_router_key="test"), transport=httpx.MockTransport(reply)
    )
    try:
        options = {
            "c1": RouteCandidate(group="g1", description="forecast"),
            "c2": RouteCandidate(group="g1", description="forecast", action="continue"),
        }
        with pytest.raises(ExtensionError, match="429"):
            await ext.select(RouteRequest(state=RouteState(text="tomorrow"), candidates=options))
        assert len(calls) == 3 and calls[0] == calls[1] != calls[2]
    finally:
        await ext.on_shutdown()
