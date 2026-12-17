from typing import Annotated

import pytest
from nonebot.adapters import Message
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteSpec, matcher, on_route
from nonebot_plugin_strategy_router.matcher import RouteRegistry


def test_declaration(monkeypatch):
    reg = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", reg)
    item = on_route("weather", "weather")
    with pytest.raises(ValueError):
        reg.freeze()

    @item.handle()
    async def handle(message: Annotated[Message, EventMessage()]):
        return "ok"

    with pytest.raises(ValueError):
        item.handle()(handle)
    with pytest.raises(ValueError):
        on_route("weather", "duplicate")
    reg.freeze()
    assert reg.get("weather").handlers[0].call is handle
    with pytest.raises(RuntimeError):
        reg.add(item.spec)


def test_invalid_declaration():
    with pytest.raises(ValueError):
        RouteSpec(route_id="*", description="bad")
    with pytest.raises(ValueError):
        RouteSpec(route_id="bad", description="bad", effect="write")


def test_failed_declaration_can_be_corrected(monkeypatch):
    reg = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", reg)

    async def broken(message, extra):
        pass

    async def valid(message: Annotated[Message, EventMessage()]):
        return "ok"

    with pytest.raises(ValueError, match="Unknown parameter"):
        on_route("demo", "Demo", handlers=[broken])
    on_route("demo", "Demo", handlers=[valid])
    reg.freeze()
    assert reg.get("demo").handlers[0].call is valid
