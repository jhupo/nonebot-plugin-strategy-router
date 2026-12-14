import pytest

from nonebot_plugin_strategy_router import RouteSpec, matcher, on_route
from nonebot_plugin_strategy_router.matcher import RouteRegistry


def test_declaration(monkeypatch):
    reg = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", reg)
    item = on_route("weather", "weather", permission_node="router.use")
    with pytest.raises(ValueError):
        reg.freeze()

    @item.handle()
    async def handle(message):
        return "ok"

    with pytest.raises(ValueError):
        item.handle()(handle)
    with pytest.raises(ValueError):
        on_route("weather", "duplicate", permission_node="router.use")
    reg.freeze()
    assert reg.get("weather").handlers[0].call is handle
    with pytest.raises(RuntimeError):
        reg.add(item.spec)


def test_invalid_declaration():
    with pytest.raises(ValueError):
        RouteSpec(route_id="bad", description="bad", permission_node="*")
    with pytest.raises(ValueError):
        RouteSpec(route_id="bad", description="bad", permission_node="router.use", effect="write")


def test_failed_declaration_can_be_corrected(monkeypatch):
    reg = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", reg)
    spec = RouteSpec(route_id="demo", description="Demo", permission_node="router.use")

    async def broken(message, extra):
        pass

    async def valid(message):
        return "ok"

    with pytest.raises(TypeError):
        matcher.declare(spec, broken)
    assert matcher.declare(spec, valid) is valid
    reg.freeze()
    assert reg.get("demo").handlers[0].call is valid
