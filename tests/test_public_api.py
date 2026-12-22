"""Contract tests for third-party route authors using the public entry point."""

import asyncio
from inspect import Parameter, signature
from typing import Annotated

import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.matcher import matchers
from nonebot.params import Depends
from nonebot.rule import TrieRule, command

from nonebot_plugin_strategy_router import RouteContext, RouteSpec, on_route


def test_public_signature_tracks_route_spec(router):
    params = signature(on_route).parameters
    assert not any(p.kind is Parameter.VAR_KEYWORD for p in params.values())
    assert {"route_id", "version", "description", "permission", "shareable"} <= params.keys()
    assert RouteSpec.model_fields.keys() <= params.keys()
    defaults = {k: params[k].default for k, v in RouteSpec.model_fields.items() if not v.is_required() and k in params}
    route = on_route("demo", "Demo")
    assert route.spec == RouteSpec(route_id="demo", description="Demo", **defaults)
    assert route.type == "message" and not hasattr(route, "command_matcher")
    notice = on_route("notice", "Notice", event_types={"notice"})
    assert notice.type == "notice"
    both = on_route("both", "Both", event_types={"message", "notice"})
    assert both.type == ""


@pytest.mark.parametrize(
    "options", [{"priority": "1"}, {"block": 1}, {"temp": "true"}, {"expire_time": 1}, {"force_whitespace": 1}]
)
def test_invalid_command_never_registers(router, options):
    with pytest.raises(TypeError):
        on_route("stock", "Stock", cmd="stock", **options)
    assert not router.registry.snapshot()


def test_failed_native_registration_can_be_retried(router, monkeypatch):
    monkeypatch.setattr(TrieRule, "prefix", type(TrieRule.prefix)())
    command("existing")

    with pytest.raises(TypeError):
        on_route("stock", "Stock", cmd="stock", aliases={"lookup"})
    assert not router.registry.snapshot()
    route = on_route("stock", "Stock")
    assert router.registry.get("stock") is route
    assert set(TrieRule.prefix) == {"/existing"}


async def test_nested_dependency_can_consume_a_previous_attachment(router, bot, event):
    route = on_route("report", "Report", accepts={"text", "file"})
    seen = []

    async def attachment(ctx: RouteContext):
        return ctx.attachments[0]

    async def inspect_file(value: Annotated[object, Depends(attachment)]):
        seen.append(value)

    @route.handle(parameterless=[Depends(inspect_file)])
    async def run(incoming: Event):
        assert incoming is follow
        await route.finish("ok")

    router.registry.freeze()
    upload = event([MessageSegment("file", {"name": "example"})])
    assert (await router.dispatch(bot, upload)).status == "clarify"
    follow = event("Report")
    assert (await router.dispatch(bot, follow)).status == "dispatched"
    await asyncio.gather(*tuple(router._running_handlers))
    assert bot.send.await_args.kwargs["message"] == "ok"
    assert seen[0].previous and seen[0].segment is upload.message[0]


@pytest.mark.parametrize("action", ["got", "receive"])
def test_waiters_are_local_at_declaration(router, action):
    route = on_route("demo", "Demo")
    assert callable(getattr(route, action)("field"))
    assert not any(route in group for group in matchers.values())
    assert not route.handlers


@pytest.mark.parametrize("options", [{"state": []}, {"timeout": 0}, {"formats": [" "]}, {"requires": [""]}])
def test_invalid_route_options_are_rejected_before_registration(router, options):
    with pytest.raises((TypeError, ValueError)):
        on_route("report", "Report", **options)
    assert not router.registry.snapshot()
