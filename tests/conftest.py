import itertools
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, PrivateMessageEvent
from nonebug import NONEBOT_INIT_KWARGS, NONEBOT_START_LIFESPAN

_tmp = tempfile.TemporaryDirectory()
kwargs = dict(
    driver="~none",
    superusers={"101", "102"},
    command_start={"/"},
    sqlalchemy_database_url="sqlite+aiosqlite:///" + (Path(_tmp.name) / "router.db").as_posix(),
    alembic_startup_check=False,
    strategy_router_enabled=True,
    strategy_router_entry="mention",
    strategy_router_provider="fakes",
    uniperm_cache_ttl_seconds=0,
)
nonebot.init(**kwargs)
nonebot.get_driver().register_adapter(Adapter)
from tarina.lang import lang

nonebot.require("nonebot_plugin_strategy_router")
lang.select("en-US")

from fakes import RulesProvider
from nonebot_plugin_orm import _init_orm

from nonebot_plugin_strategy_router import Config, RouteSpec, lifecycle, matcher
from nonebot_plugin_strategy_router.matcher import RouteRegistry
from nonebot_plugin_strategy_router.router import Router
from nonebot_plugin_strategy_router.storage import TaskStore


def pytest_configure(config):
    config.stash[NONEBOT_INIT_KWARGS] = kwargs
    config.stash[NONEBOT_START_LIFESPAN] = False


@pytest.fixture(scope="session", autouse=True)
def orm():
    _init_orm()


@pytest.fixture(autouse=True)
async def db(orm):
    from nonebot_plugin_orm import _engines, _metadatas
    from uniperm.cache import cache

    cache.invalidate()
    engine = _engines[""]
    async with engine.begin() as conn:
        await conn.run_sync(_metadatas[""].drop_all)
        await conn.run_sync(_metadatas[""].create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
def bot():
    bot = Bot(SimpleNamespace(get_name=lambda: "OneBot V11", config=nonebot.get_driver().config), "42")
    bot.send = AsyncMock(return_value={"message_id": 1})
    return bot


@pytest.fixture
def event():
    ids = itertools.count(1)

    def build(text="weather", user=101, mid=None, **extra):
        msg = Message(text)
        return PrivateMessageEvent(
            time=123456,
            self_id=42,
            post_type="message",
            sub_type="friend",
            user_id=user,
            message_type="private",
            message_id=mid or next(ids),
            message=msg,
            original_message=msg.copy(),
            raw_message=str(msg),
            font=0,
            sender={"user_id": user, "nickname": "A"},
            to_me=True,
            **extra,
        )

    return build


@pytest.fixture
def make():
    def build(*routes, provider=None, clock=None, **overrides):
        overrides.setdefault("strategy_router_provider", "fakes")
        config = Config(strategy_router_enabled=True, **overrides)
        registry = RouteRegistry()
        for route, handler in routes:
            if isinstance(route, str):
                route = {"route_id": route}
            spec = RouteSpec(**{"description": route["route_id"], "permission_node": "router.use", **route})
            registry.declare(spec, handler)
        registry.freeze()
        store = TaskStore(config, **({"clock": clock} if clock else {}))
        return Router(registry, provider or RulesProvider(), store)

    return build


@pytest.fixture
def router(monkeypatch):
    registry = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", registry)
    config = Config(strategy_router_enabled=True, strategy_router_provider="fakes")
    instance = Router(registry, RulesProvider(), TaskStore(config))
    monkeypatch.setattr(lifecycle, "runtime", instance)
    return instance
