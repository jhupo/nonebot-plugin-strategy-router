import json

import httpx
import pytest

from nonebot_plugin_strategy_router import Config, ExtensionError, RouteCandidate, RouteRequest, RouteState
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension


@pytest.mark.parametrize("invalid", [None, "refusal", "incomplete", "extra", "missing", "duplicate"])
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
        obj = {"key": "c1", "status": "matched", "alternatives": []}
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

    p = OpenAIExtension(
        Config(strategy_router_key="test", strategy_router_model="model"),
        transport=httpx.MockTransport(respond),
    )
    try:
        coro = p.select(
            RouteRequest(
                state=RouteState(text="sales"), candidates={"c1": RouteCandidate(group="g1", description="sales")}
            )
        )
        if invalid:
            with pytest.raises(ExtensionError):
                await coro
        else:
            assert (await coro).key == "c1"
    finally:
        await p.on_shutdown()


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

    class spy(client):
        def __init__(self, **kwargs):
            created.append(kwargs["trust_env"])
            super().__init__(**kwargs)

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
                                "text": json.dumps({"status": "no_match", "key": None, "alternatives": []}),
                            }
                        ],
                    }
                ],
            },
        )

    provider = OpenAIExtension(cfg, transport=httpx.MockTransport(respond))
    try:
        assert (
            await provider.select(
                RouteRequest(
                    state=RouteState(text="hi"), candidates={"c1": RouteCandidate(group="g1", description="sales")}
                )
            )
        ).status == "no_match"
        assert created == [True]
    finally:
        await provider.on_shutdown()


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


@pytest.mark.parametrize("backend", ["openai", "@openai", "jev", "@jev"])
def test_gateway_never_inherits_unrelated_key(backend):
    cls = OpenAIExtension if backend.endswith("openai") else JevExtension
    with pytest.raises(ExtensionError, match="STRATEGY_ROUTER_KEY"):
        cls(
            Config(
                strategy_router_enabled=True,
                strategy_router_extension="@" + backend.lstrip("@"),
                strategy_router_model="test",
                strategy_router_baseurl="https://gateway.example/v1",
                openai_api_key="unrelated",
                typesafe_api_key="unrelated",
                llm_api_key="unrelated",
            )
        )


def test_profiles_and_replay_identity():
    cfg = Config(strategy_router_key="sensitive", strategy_router_model="example")
    assert "sensitive" not in repr(cfg) and "strategy_router_key" not in cfg.model_dump()
    assert cfg.strategy_router_baseurl is None
    assert (
        cfg.provider_id
        == Config(
            strategy_router_extension="@openai",
            strategy_router_key="another",
            strategy_router_model="example",
        ).provider_id
    )
    assert (
        cfg.provider_id != Config(strategy_router_model="example", strategy_router_reasoning_effort="low").provider_id
    )
    with pytest.raises(ValueError):
        Config(strategy_router_reasoning_effort="typo")
    with pytest.raises(ExtensionError):
        OpenAIExtension(Config(strategy_router_enabled=True, strategy_router_model="test", strategy_router_key=" "))
    with pytest.raises(ExtensionError):
        OpenAIExtension(Config(strategy_router_enabled=True, strategy_router_key="test"))
