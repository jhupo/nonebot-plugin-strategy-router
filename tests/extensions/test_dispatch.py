import asyncio
import json
from typing import Annotated

import httpx
import httpx2
import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import Config
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension


@pytest.mark.parametrize("backend", ["openai", "jev"])
async def test_native_delivery_across_providers(backend, make, event, bot):
    calls, seen = [], []

    async def reply(req):
        calls.append(req)
        assert b"private-file" not in req.content
        if backend == "jev":
            assert req.url.host == "api.typesafe.ai"
            return httpx2.Response(
                200, json={"model": "test", "usage": {}, "answers": {"fits": {"type": "noul", "noul": 0.95}}}
            )
        assert req.url.host == "api.openai.com"
        text = json.dumps({"status": "matched", "key": "c1", "alternatives": []})
        output = [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            }
        ]
        return httpx.Response(200, json={"status": "completed", "output": output})

    async def handle(message: Annotated[Message, EventMessage()]):
        seen.append(message)
        return "ok"

    transport = (httpx2 if backend == "jev" else httpx).MockTransport(reply)
    if backend == "jev":
        provider = JevExtension(
            Config(strategy_router_extension="@jev", strategy_router_key="test"), transport=transport
        )
    else:
        provider = OpenAIExtension(
            Config(strategy_router_key="test", strategy_router_model="test"), transport=transport
        )
    r = make(({"route_id": "analyze", "accepts": ["file", "text"]}, handle), provider=provider)
    e = event(
        Message(
            [
                MessageSegment.text("analyze\n"),
                MessageSegment("file", {"name": "private-file"}),
            ]
        )
    )
    try:
        assert (await r.dispatch(bot, e)).status == "dispatched"
        await asyncio.gather(*tuple(r._running_handlers))
        assert (await r.dispatch(bot, e)).status == "duplicate"
        assert len(calls) == len(seen) == 1 and seen[0] is e.message
    finally:
        await r.aclose()
