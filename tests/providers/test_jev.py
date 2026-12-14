import json

import httpx
import pytest

from nonebot_plugin_strategy_router import Config, ProviderError, RouteOption, RouteState
from nonebot_plugin_strategy_router.providers.jev import JevProvider


@pytest.mark.parametrize(
    ("count", "fits", "score", "expected"),
    [
        (0, 0, 0, "no_match"),
        (1, 0.7, 0, "matched"),
        (1, 0.3, 0, "no_match"),
        (2, 0.2, 0.99, "no_match"),
        (2, 0.5, 0.95, "ambiguous"),
        (2, 0.8, 0.51, "ambiguous"),
        (2, 0.9, 0.75, "matched"),
        (2, 0.9, 1.5, "invalid"),
        (2, 0.9, None, "invalid"),
    ],
)
async def test_jev(count, fits, score, expected):
    calls = []

    async def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.path == "/v1/systemone"
        assert body["questions"]["fits"]["type"] == "noul"
        answers = {"fits": {"noul": fits}}
        if count > 1:
            assert body["questions"]["route"]["type"] == "choice"
            answers["route"] = {
                "choice": "c1" if score is not None else "bad",
                "probabilities": {"c1": score or 1, "c2": 1 - (score or 1)},
            }
        else:
            assert set(body["questions"]) == {"fits"}
        return httpx.Response(200, json={"answers": answers})

    p = JevProvider(
        Config(strategy_router_provider="jev", strategy_router_key="test"),
        transport=httpx.MockTransport(respond),
    )
    try:
        coro = p.decide(
            state=RouteState(text="sales"),
            options={f"c{i + 1}": RouteOption(description="sales") for i in range(count)},
        )
        if expected == "invalid":
            with pytest.raises(ProviderError):
                await coro
        else:
            assert (await coro).status == expected
        assert len(calls) == int(count != 0)
    finally:
        await p.aclose()


async def test_shared_jev_profile_does_not_forward_openai_options():
    cfg = Config(
        strategy_router_provider="jev",
        strategy_router_enabled=True,
        strategy_router_model="test-jev",
        strategy_router_baseurl="https://routing.example/custom/",
        strategy_router_key="test-only",
        strategy_router_reasoning_effort="low",
    )
    default = Config(strategy_router_provider="~jev")
    assert str(default.strategy_router_baseurl) == "https://api.typesafe.ai/v1"
    assert default.strategy_router_model == "jev-1.14.0"
    assert (
        cfg.provider_id
        != Config(strategy_router_provider="jev", strategy_router_model="test-jev").provider_id
    )

    def respond(request):
        assert str(request.url) == "https://routing.example/custom/systemone"
        assert request.headers["Authorization"] == "Bearer test-only"
        body = json.loads(request.content)
        assert body["model"] == "test-jev" and set(body) == {"state", "model", "questions"}
        return httpx.Response(200, json={"answers": {"fits": {"noul": 0.8}}})

    provider = JevProvider(cfg, transport=httpx.MockTransport(respond))
    try:
        assert (
            await provider.decide(
                state=RouteState(text="test"), options={"c1": RouteOption(description="test")}
            )
        ).key == "c1"
    finally:
        await provider.aclose()
