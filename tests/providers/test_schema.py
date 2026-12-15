import json
from importlib.resources import files

import httpx
import pytest

from nonebot_plugin_strategy_router import (
    Config,
    ProviderError,
    RouteDecision,
    RouteInput,
    RouteOption,
    RouteState,
    RouteTurn,
)
from nonebot_plugin_strategy_router.providers.jev import JevProvider
from nonebot_plugin_strategy_router.providers.openai import OpenAIProvider


async def test_shared_prompt_input_and_output():
    requests = []

    def respond(req):
        requests.append(json.loads(req.content))
        if req.url.host == "api.typesafe.ai":
            return httpx.Response(
                200,
                json={
                    "answers": {
                        "fits": {"noul": 0.9},
                        "route": {"choice": "c2", "probabilities": {"c1": 0.1, "c2": 0.9}},
                    }
                },
            )
        content = {"type": "output_text", "text": RouteDecision.matched("c2").model_dump_json()}
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [content]}],
            },
        )

    state = RouteState(
        text="compare with yesterday",
        attachments=("file",),
        summary="sales",
        question="Which day?",
        status="waiting_input",
        history=(RouteTurn(text="preview", reply="Which day?"),),
    )
    options = {
        "c1": RouteOption(description="weather", action="resume", summary="Paris forecast"),
        "c2": RouteOption(description="sales", continuation=True),
    }
    for backend, cls in (("openai", OpenAIProvider), ("jev", JevProvider)):
        config = Config(
            strategy_router_provider=backend,
            strategy_router_model="test",
            strategy_router_key="test",
        )
        provider = cls(config, transport=httpx.MockTransport(respond))
        try:
            assert await provider.decide(state=state, options={}) == RouteDecision.no_match()
            assert await provider.decide(state=state, options=options) == RouteDecision.matched("c2")
        finally:
            await provider.aclose()
    openai, jev = requests
    assert openai["input"] == jev["state"]
    wire = json.loads(jev["state"])
    assert wire["state"]["history"] == [{"text": "preview", "reply": "Which day?"}]
    assert wire["options"]["c1"]["action"] == "resume"
    assert wire["options"]["c2"]["action"] == "continue"
    assert "continuation" not in wire["options"]["c2"]
    assert RouteInput.model_validate_json(jev["state"]) == RouteInput(state=state, options=options)
    prompt = (
        files("nonebot_plugin_strategy_router.providers").joinpath("routing.md").read_text(encoding="utf-8").strip()
    )
    assert prompt.startswith("# Role") and openai["instructions"].startswith(prompt)
    assert all(q["instructions"].startswith(prompt) for q in jev["questions"].values())
    fmt = openai["text"]["format"]
    schema = fmt["schema"]
    assert fmt["strict"] and schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "key"}
    assert schema["properties"]["key"]["enum"] == ["c1", "c2", None]


@pytest.mark.parametrize(
    "fits",
    [
        {"noul": True},
        {"noul": "0.9"},
        {"noul": -1},
        {"noul": 1.1},
        {},
        {"type": "choice", "noul": 0.9},
    ],
)
async def test_invalid_jev_answers(fits):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"answers": {"fits": fits}}))
    provider = JevProvider(Config(strategy_router_provider="jev", strategy_router_key="test"), transport=transport)
    try:
        with pytest.raises(ProviderError):
            await provider.decide(state=RouteState(text="test"), options={"c1": RouteOption(description="test")})
    finally:
        await provider.aclose()


@pytest.mark.parametrize("cls,other", [(OpenAIProvider, "jev"), (JevProvider, "openai")])
def test_wrong_backend_cannot_use_selected_credentials(cls, other):
    with pytest.raises(ProviderError, match="does not match"):
        cls(
            Config(
                strategy_router_provider=other,
                strategy_router_model="test",
                strategy_router_key="test",
            )
        )
