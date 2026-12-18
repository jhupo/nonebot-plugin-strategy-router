import json
from base64 import b64encode
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.message import handle_event

from nonebot_plugin_strategy_router import (
    Config,
    RouteCandidate,
    RouteContext,
    RouteDecision,
    RouteRequest,
    RouteResult,
    RouteState,
    on_route,
)
from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension
from nonebot_plugin_strategy_router.router import selector

PNG = b"\x89PNG\r\n\x1a\nfirst"
JPEG = b"\xff\xd8\xffsecond"
IMAGES = (("image/png", PNG), ("image/jpeg", JPEG))


def photo(name="first"):
    return MessageSegment("image", {"file": name, "url": f"https://example.org/{name}"})


@pytest.fixture
def vision(router, monkeypatch):
    router.config.strategy_router_enable_images = True
    router.extension.supports_images = True
    router.extension.select = AsyncMock(return_value=RouteDecision.matched("c1"))
    fetch = AsyncMock(side_effect=[PNG, JPEG])
    monkeypatch.setattr(selector, "image_fetch", fetch)
    return fetch


@pytest.mark.parametrize("caption", ["", "identify these"])
async def test_message_images(router, bot, event, vision, caption):
    original = event([photo(), MessageSegment.text(caption), photo("second")])
    seen = []
    route = on_route("demo", "identify", accepts={"text", "image"})

    @route.handle()
    async def handle(event: Event, ctx: RouteContext):
        seen.append((event, ctx))
        return "ok"

    await handle_event(bot, original)
    request = router.extension.select.await_args.args[0]
    assert request.images == IMAGES and request.state.text == caption
    assert "images" not in request.model_dump() and "example.org" not in request.model_dump_json()
    assert "first" not in repr(request)
    assert seen[0][0] is original and seen[0][1].attachments[0].segment is original.message[0]
    assert vision.await_count == 2


@pytest.mark.parametrize("enabled, supported", [(False, True), (True, False)])
async def test_image_opt_in(router, bot, event, vision, enabled, supported):
    router.config.strategy_router_enable_images = enabled
    router.extension.supports_images = supported
    on_route("demo", "identify", accepts={"text", "image"})
    assert (await router.dispatch(bot, event([photo()]))).status == "clarify"
    router.extension.select.assert_not_awaited()
    await router.dispatch(bot, event([photo(), MessageSegment.text("demo")], user=102))
    assert not router.extension.select.await_args.args[0].images
    vision.assert_not_awaited()


async def test_explicit_and_expected_image_never_uploaded(router, bot, event, vision):
    route = on_route("demo", "identify", accepts={"text", "image"})

    @route.handle()
    async def handle(ctx: RouteContext):
        return "ok" if ctx.attachments else RouteResult("upload", "need_input", missing=("image",))

    assert (await router.dispatch(bot, event([photo()]), route_id="demo")).status == "done"
    first = await router.dispatch(bot, event("demo", user=102), route_id="demo")
    result = await router.dispatch(bot, event([photo()], user=102))
    assert result.status == "done" and result.task_id == first.task_id
    vision.assert_not_awaited()
    router.extension.select.assert_not_awaited()


async def test_no_candidate_skips_images(router, bot, event, vision):
    async def deny():
        return False

    on_route("demo", "identify", accepts={"image"}, permission=deny)
    assert (await router.dispatch(bot, event([photo()]))).status == "incompatible"
    vision.assert_not_awaited()
    router.extension.select.assert_not_awaited()


@pytest.mark.parametrize("data", [None, OSError(), b"GIF89a"])
async def test_unreadable_image(router, bot, event, vision, data):
    on_route("demo", "identify", accepts={"image"})
    vision.side_effect = [data]
    result = await router.dispatch(bot, event([photo()]))
    assert result.status == "incompatible" and "PNG" in result.message
    router.extension.select.assert_not_awaited()


async def test_too_many_images(router, bot, event, vision):
    on_route("demo", "identify", accepts={"image"})
    assert (await router.dispatch(bot, event([photo() for _ in range(5)]))).status == "too_large"
    vision.assert_not_awaited()
    router.extension.select.assert_not_awaited()


async def test_openai_image_wire():
    def respond(req):
        body = json.loads(req.content)
        text, *images = body["input"][0]["content"]
        assert text["type"] == "input_text" and json.loads(text["text"])["state"]["text"] == ""
        assert [v["image_url"] for v in images if v["type"] == "input_image"] == [
            f"data:{mime};base64,{b64encode(data).decode()}" for mime, data in IMAGES
        ]
        decision = RouteDecision.matched("c1").model_dump_json()
        output = [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": decision}]}]
        return httpx.Response(200, json={"status": "completed", "output": output})

    ext = OpenAIExtension(
        Config(strategy_router_key="test", strategy_router_model="model"), transport=httpx.MockTransport(respond)
    )
    try:
        req = RouteRequest(
            state=RouteState(text=""), images=IMAGES, candidates={"c1": RouteCandidate(group="g1", description="demo")}
        )
        assert (await ext.select(req)).key == "c1"
    finally:
        await ext.on_shutdown()


async def test_jev_image_wire_both_stages():
    calls = []

    def respond(req):
        assert req.headers["TypeSafe-Danger-Zone-Images"] == "true"
        header = f"Content-Type: {req.headers['content-type']}\r\n\r\n".encode()
        parts = BytesParser(policy=policy.default).parsebytes(header + req.content).iter_parts()
        body = json.loads(next(parts).get_payload(decode=True))
        state = body["state"]["state"]
        assert state["text"] == "demo" and len(state["images"]) == 2
        assert [body["assets"][ref]["part"] for ref in state["images"]] == ["asset-0", "asset-1"]
        assert [part.get_payload(decode=True) for part in parts] == [PNG, JPEG]
        calls.append(state)
        answers = {"fits": {"type": "noul", "noul": 0.99}}
        if "route" in body["questions"]:
            answers["route"] = {
                "type": "choice",
                "choice": "c2",
                "confidence": 0.99,
                "probabilities": {"c1": 0.01, "c2": 0.99},
            }
        return httpx2.Response(200, json={"model": "test", "usage": {}, "answers": answers})

    ext = JevExtension(
        Config(strategy_router_extension="@jev", strategy_router_key="test"), transport=httpx2.MockTransport(respond)
    )
    try:
        new = RouteCandidate(group="g1", description="demo")
        req = RouteRequest(
            state=RouteState(text="demo", summary="private"),
            images=IMAGES,
            candidates={"c1": new, "c2": new.model_copy(update={"action": "continue"})},
        )
        assert (await ext.select(req)).key == "c2"
        assert len(calls) == 2 and "summary" not in calls[0] and calls[1]["summary"] == "private"
    finally:
        await ext.on_shutdown()


async def test_single_image_via_uniseg(router, bot, event):
    router.config.strategy_router_enable_images = True
    router.extension.supports_images = True
    router.extension.select = AsyncMock(return_value=RouteDecision.matched("c1"))
    bot.adapter.request = AsyncMock(return_value=SimpleNamespace(content=PNG))
    route = on_route("demo", "inspect", accepts={"image"})

    @route.handle()
    async def handle():
        return "received"

    result = await router.dispatch(bot, event([photo()]))
    assert result.message == "received"
    assert router.extension.select.await_args.args[0].images == IMAGES[:1]
    bot.adapter.request.assert_awaited_once()


async def test_permission_revoked_while_loading(router, bot, event, vision):
    allowed = True

    async def permits():
        return allowed

    async def fetch(*args):
        nonlocal allowed
        allowed = False
        return PNG

    vision.side_effect = fetch
    on_route("demo", "inspect", accepts={"image"}, permission=permits)
    result = await router.dispatch(bot, event([photo()]))
    assert result.status == "denied"
    vision.assert_awaited_once()
    router.extension.select.assert_not_awaited()


async def test_image_total_limit(router, bot, event, vision):
    on_route("demo", "inspect", accepts={"image"})
    vision.side_effect = [PNG, JPEG + bytes(10 * 1024 * 1024)]
    assert (await router.dispatch(bot, event([photo(), photo()]))).status == "too_large"
    router.extension.select.assert_not_awaited()


def test_image_opt_in_changes_replay_scope():
    assert not Config().strategy_router_enable_images
    assert Config().provider_id != Config(strategy_router_enable_images=True).provider_id
