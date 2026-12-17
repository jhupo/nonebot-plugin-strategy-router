import json
from importlib.resources import files

import httpx
import httpx2
import pytest

from nonebot_plugin_strategy_router import (
    Config,
    ExtensionError,
    RouteCandidate,
    RouteDecision,
    RouteRequest,
    RouteState,
    RouteTurn,
)
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension


async def test_shared_prompt_input_and_output():
    requests = []

    def respond(req):
        requests.append(json.loads(req.content))
        if req.url.host == "api.typesafe.ai":
            return httpx2.Response(
                200,
                json={
                    "usage": {},
                    "model": "test",
                    "answers": {
                        "fits": {"type": "noul", "noul": 0.9},
                        "route": {
                            "type": "choice",
                            "confidence": 0.9,
                            "choice": "c2",
                            "probabilities": {"c1": 0.1, "c2": 0.9},
                        },
                    },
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
        "c1": RouteCandidate(group="g1", description="weather", action="resume", summary="Paris forecast"),
        "c2": RouteCandidate(group="g2", description="sales", action="continue"),
    }
    for backend, cls in (("openai", OpenAIExtension), ("jev", JevExtension)):
        config = Config(
            strategy_router_extension="@" + backend,
            strategy_router_model="test",
            strategy_router_key="test",
        )
        provider = cls(config, transport=(httpx2 if backend == "jev" else httpx).MockTransport(respond))
        try:
            with pytest.raises(ValueError):
                RouteRequest(state=state, candidates={})
            assert await provider.select(RouteRequest(state=state, candidates=options)) == RouteDecision.matched("c2")
        finally:
            await provider.on_shutdown()
    openai, jev = requests
    assert "history" not in json.loads(jev["state"])["state"]
    wire = json.loads(openai["input"])
    assert wire["state"]["history"] == [{"text": "preview", "reply": "Which day?"}]
    assert wire["candidates"]["c1"]["action"] == "resume"
    assert wire["candidates"]["c2"]["action"] == "continue"
    assert "continuation" not in wire["candidates"]["c2"]
    assert RouteRequest.model_validate_json(openai["input"]) == RouteRequest(state=state, candidates=options)
    prompt = (
        files("nonebot_plugin_strategy_router.builtins.extensions.openai")
        .joinpath("prompt.md")
        .read_text(encoding="utf-8")
        .strip()
    )
    assert prompt.startswith("# Role") and openai["instructions"].startswith(prompt)
    assert all(q["instructions"].startswith(prompt.split("## Output contract")[0]) for q in jev["questions"].values())
    fmt = openai["text"]["format"]
    schema = fmt["schema"]
    assert fmt["strict"] and schema["additionalProperties"] is False
    assert set(schema["required"]) == {"status", "key", "alternatives"}
    assert schema["properties"]["key"]["anyOf"][0]["enum"] == ["c1", "c2"]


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
    transport = httpx2.MockTransport(
        lambda req: httpx2.Response(
            200, json={"usage": {}, "model": "test", "answers": {"fits": {"type": "noul", **fits}}}
        )
    )
    provider = JevExtension(Config(strategy_router_extension="@jev", strategy_router_key="test"), transport=transport)
    try:
        with pytest.raises(ExtensionError):
            await provider.select(
                RouteRequest(
                    state=RouteState(text="test"), candidates={"c1": RouteCandidate(group="g1", description="test")}
                )
            )
    finally:
        await provider.on_shutdown()


@pytest.mark.parametrize("cls,other", [(OpenAIExtension, "jev"), (JevExtension, "openai")])
def test_wrong_backend_cannot_use_selected_credentials(cls, other):
    with pytest.raises(ExtensionError, match="does not match"):
        cls(
            Config(
                strategy_router_extension="@" + other,
                strategy_router_model="test",
                strategy_router_key="test",
            )
        )
