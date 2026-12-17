import pytest
from fakes import RulesExtension

from nonebot_plugin_strategy_router import ExtensionError
from nonebot_plugin_strategy_router.extension import load_extension


@pytest.mark.parametrize("path", ["fakes", "fakes:RulesExtension"])
async def test_load(path):
    p = load_extension(path)
    assert type(p) is RulesExtension
    await p.on_startup()
    await p.on_shutdown()


@pytest.mark.parametrize(
    "path",
    [
        "missing_router_package",
        "fakes:Base",
        "fakes:RouteDecision",
        "@jev+@openai",
        "~missing",
        "@openai",
        "@jev",
    ],
)
def test_invalid(path):
    with pytest.raises((ExtensionError, ValueError, ImportError, TypeError, AttributeError)):
        load_extension(path)
