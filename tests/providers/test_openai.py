import json

import httpx
import pytest

from nonebot_plugin_strategy_router import Config, ProviderError, RouteOption, RouteState
from nonebot_plugin_strategy_router.providers.openai import OpenAIProvider


@pytest.mark.parametrize(
    "invalid", [None, "refusal", "incomplete", "unknown", "extra", "missing", "duplicate"]
)
async def test_responses(invalid):
    async def respond(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/responses" and request.method == "POST"
        assert (
            body["text"]["format"]["strict"]
            and body["store"] is body["stream"] is False
            and "background" not in body
            and "reasoning" not in body
        )
        assert "tools" not in body and "previous_response_id" not in body
        obj = {"key": "xxx" if invalid == "unknown" else "c1", "status": "matched"}
        if invalid == "extra":
            obj["input"] = "overridden"
        if invalid == "missing":
            del obj["key"]
        output = [
            {"type": "reasoning"},
            {
                "type": "message",
                "role": "assistant",
                "content": [
                    {
                        "type": "refusal" if invalid == "refusal" else "output_text",
                        "text": json.dumps(obj),
                    }
                ],
            },
        ]
        if invalid == "duplicate":
            output.append(output[-1])
        return httpx.Response(
            200,
            json={
                "output": output,
                "status": "incomplete" if invalid == "incomplete" else "completed",
            },
        )

    p = OpenAIProvider(
        Config(strategy_router_key="test", strategy_router_model="model"),
        transport=httpx.MockTransport(respond),
    )
    try:
        coro = p.decide(
            state=RouteState(text="sales"), options={"c1": RouteOption(description="sales")}
        )
        if invalid:
            with pytest.raises(ProviderError):
                await coro
        else:
            assert (await coro).key == "c1"
    finally:
        await p.aclose()


@pytest.mark.parametrize("effort", ["none", "minimal", "low", "medium", "high", "xhigh", "max"])
async def test_gateway_and_transport(monkeypatch, effort):
    cfg = Config(
        strategy_router_enabled=True,
        strategy_router_model="test-model",
        strategy_router_reasoning_effort=effort,
        strategy_router_key="test-gateway",
        strategy_router_baseurl="https://gateway.example/v1/",
        openai_api_key="unrelated",
        strategy_router_trust_env=True,
    )
    created = []
    client = httpx.AsyncClient

    def spy(**kwargs):
        created.append(kwargs["trust_env"])
        return client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", spy)

    def respond(req):
        assert str(req.url) == "https://gateway.example/v1/responses"
        assert req.headers["Authorization"] == "Bearer test-gateway"
        body = json.loads(req.content)
        assert body["reasoning"] == {"effort": effort}
        assert body["model"] == "test-model" and "background" not in body

        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "role": "assistant",
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps({"status": "no_match", "key": None}),
                            }
                        ],
                    }
                ],
            },
        )

    provider = OpenAIProvider(cfg, transport=httpx.MockTransport(respond))
    try:
        assert (
            await provider.decide(
                state=RouteState(text="hi"), options={"c1": RouteOption(description="sales")}
            )
        ).status == "no_match"
        assert created == [True]
    finally:
        await provider.aclose()


@pytest.mark.parametrize(
    "url",
    [
        "http://remote.example/v1",
        "https://user@host/v1",
        "https://host/v1?debug=true",
        "https://host/v1#fragment",
    ],
)
def test_invalid_gateway(url):
    with pytest.raises(ValueError):
        Config(strategy_router_baseurl=url)


@pytest.mark.parametrize("backend", ["openai", "~openai", "jev", "~jev"])
def test_gateway_never_inherits_unrelated_key(backend):
    with pytest.raises(ValueError, match="STRATEGY_ROUTER_KEY"):
        Config(
            strategy_router_enabled=True,
            strategy_router_provider=backend,
            strategy_router_model="test",
            strategy_router_baseurl="https://gateway.example/v1",
            openai_api_key="unrelated",
            typesafe_api_key="unrelated",
            llm_api_key="unrelated",
        )


def test_profiles_and_replay_identity():
    cfg = Config(strategy_router_key="sensitive", strategy_router_model="example")
    assert "sensitive" not in repr(cfg) and "strategy_router_key" not in cfg.model_dump()
    assert str(cfg.strategy_router_baseurl) == "https://api.openai.com/v1"
    assert (
        cfg.provider_id
        == Config(
            strategy_router_provider="openai",
            strategy_router_key="another",
            strategy_router_model="example",
        ).provider_id
    )
    assert (
        cfg.provider_id
        != Config(
            strategy_router_model="example", strategy_router_reasoning_effort="low"
        ).provider_id
    )
    with pytest.raises(ValueError):
        Config(strategy_router_reasoning_effort="typo")
    with pytest.raises(ValueError):
        Config(strategy_router_enabled=True, strategy_router_model="test", strategy_router_key=" ")
    with pytest.raises(ValueError):
        Config(strategy_router_enabled=True, strategy_router_key="test")
