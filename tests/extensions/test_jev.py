import json

import httpx2 as httpx
import pytest

from nonebot_plugin_strategy_router import Config, ExtensionError, RouteCandidate, RouteRequest, RouteState
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension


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
        answers = {"fits": {"type": "noul", "noul": fits}}
        if count > 1:
            assert body["questions"]["route"]["type"] == "choice"
            answers["route"] = {
                "type": "choice",
                "confidence": 0.99,
                "choice": "g1" if score is not None else "bad",
                "probabilities": {"g1": score or 1, "g2": 1 - (score or 1)},
            }
        else:
            assert set(body["questions"]) == {"fits"}
        return httpx.Response(200, json={"model": "test", "usage": {}, "answers": answers})

    p = JevExtension(
        Config(strategy_router_extension="@jev", strategy_router_key="test"),
        transport=httpx.MockTransport(respond),
    )
    try:
        if count == 0:
            with pytest.raises(ValueError):
                RouteRequest(state=RouteState(text="sales"), candidates={})
            assert not calls
            return
        coro = p.select(
            RouteRequest(
                state=RouteState(text="sales"),
                candidates={f"c{i + 1}": RouteCandidate(group=f"g{i + 1}", description="sales") for i in range(count)},
            ),
        )
        if expected == "invalid":
            with pytest.raises(ExtensionError):
                await coro
        else:
            assert (await coro).status == expected
        assert len(calls) == int(count != 0)
    finally:
        await p.on_shutdown()


async def test_shared_jev_profile_does_not_forward_openai_options():
    cfg = Config(
        strategy_router_extension="@jev",
        strategy_router_enabled=True,
        strategy_router_model="test-jev",
        strategy_router_baseurl="https://routing.example/custom/",
        strategy_router_key="test-only",
        strategy_router_reasoning_effort="low",
    )
    default = JevExtension(Config(strategy_router_extension="@jev", strategy_router_key="test"))
    await default.on_shutdown()
    assert default.model == "jev-1.14.0"
    assert cfg.provider_id != Config(strategy_router_extension="@jev", strategy_router_model="test-jev").provider_id

    def respond(request):
        assert str(request.url) == "https://routing.example/custom/v1/systemone"
        assert request.headers["Authorization"] == "Bearer test-only"
        body = json.loads(request.content)
        assert body["model"] == "test-jev" and set(body) == {"state", "model", "questions"}
        return httpx.Response(
            200, json={"model": "test", "usage": {}, "answers": {"fits": {"type": "noul", "noul": 0.8}}}
        )

    provider = JevExtension(cfg, transport=httpx.MockTransport(respond))
    try:
        assert (
            await provider.select(
                RouteRequest(
                    state=RouteState(text="test"), candidates={"c1": RouteCandidate(group="g1", description="test")}
                )
            )
        ).key == "c1"
    finally:
        await provider.on_shutdown()
