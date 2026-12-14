import pytest
from fakes import RulesProvider

from nonebot_plugin_strategy_router import Config
from nonebot_plugin_strategy_router.providers.loader import load_provider


@pytest.mark.parametrize("path", ["fakes", "fakes:RulesProvider"])
async def test_load(path):
    p = load_provider(Config(strategy_router_enabled=True, strategy_router_provider=path))
    assert type(p) is RulesProvider
    await p.startup()
    await p.aclose()


@pytest.mark.parametrize(
    "path",
    [
        "missing_router_package",
        "fakes:Base",
        "fakes:RouteDecision",
        "~jev+~openai",
        "~missing",
        "~openai",
        "~jev",
    ],
)
def test_invalid(path):
    with pytest.raises((ValueError, ImportError, TypeError, AttributeError)):
        load_provider(Config(strategy_router_enabled=True, strategy_router_provider=path))
