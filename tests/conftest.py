import itertools
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, GroupMessageEvent, Message, PrivateMessageEvent
from nonebug import NONEBOT_INIT_KWARGS, NONEBOT_START_LIFESPAN

_tmp = tempfile.TemporaryDirectory()
kwargs = dict(
    driver="~none",
    superusers={"101", "102"},
    command_start={"/"},
    sqlalchemy_database_url="sqlite+aiosqlite:///" + (Path(_tmp.name) / "router.db").as_posix(),
    alembic_startup_check=False,
    strategy_router_enabled=True,
    strategy_router_extension="fakes",
    uniperm_cache_ttl_seconds=0,
)
nonebot.init(**kwargs)
nonebot.get_driver().register_adapter(Adapter)
from tarina.lang import lang

nonebot.require("uniperm")
nonebot.require("nonebot_plugin_strategy_router")
lang.select("en-US")

from fakes import RulesExtension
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
async def db(orm, bot, event):
    from nonebot_plugin_orm import _engines, _metadatas
    from uniperm.cache import cache

    cache.invalidate()
    engine = _engines[""]
    async with engine.begin() as conn:
        await conn.run_sync(_metadatas[""].drop_all)
        await conn.run_sync(_metadatas[""].create_all)
    from nonebot_plugin_strategy_router.router.scope import Source
    from nonebot_plugin_strategy_router.storage.models import RouteGroup

    source = await Source.resolve("default", bot, event(mid=100000))
    async with TaskStore(Config()).tx() as db:
        db.add(
            RouteGroup(
                namespace=source.namespace,
                name="suite",
                routes=[
                    "a",
                    "active",
                    "analyze",
                    "b",
                    "bad",
                    "both",
                    "demo",
                    "demo.echo",
                    "demo.report",
                    "failed",
                    "files",
                    "first",
                    "form",
                    "invalid",
                    "inventory",
                    "item",
                    "jev",
                    "kb",
                    "local",
                    "native",
                    "notice",
                    "one",
                    "openai",
                    "other",
                    "r",
                    "report",
                    "restricted",
                    "route",
                    "sales",
                    "schema",
                    "second",
                    "secret",
                    "skill",
                    "skip",
                    "slow",
                    "stock",
                    "test",
                    "test.route",
                    "two",
                    "upload",
                    "weather",
                    "work",
                ],
                mode="auto",
                revision="1",
            )
        )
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
def group(bot, event):
    bot.get_group_info = AsyncMock(return_value={})
    bot.get_group_member_info = AsyncMock(return_value={"role": "member"})

    def build(text="hello", user=103, scene=11, directed=True, mid=None):
        data = event(text, user=user, mid=mid).model_dump()
        data.update(
            message_type="group", sub_type="normal", sender={"nickname": "member", "role": "member"}, to_me=directed
        )
        return GroupMessageEvent(group_id=scene, **data)

    return build


@pytest.fixture
def make():
    def build(*routes, provider=None, clock=None, **overrides):
        overrides.setdefault("strategy_router_extension", "fakes")
        overrides.setdefault("strategy_router_default_groups", ("suite",))
        config = Config(strategy_router_enabled=True, **overrides)
        registry = RouteRegistry()
        for route, handler in routes:
            if isinstance(route, str):
                route = {"route_id": route}
            options = dict(route)
            permission = options.pop("permission", None)
            spec = RouteSpec(**{"description": route["route_id"], **options})
            registry.add(spec, permission=permission, handlers=[handler])
        registry.freeze()
        store = TaskStore(config, **({"clock": clock} if clock else {}))
        return Router(registry, provider or RulesExtension(), store)

    return build


@pytest.fixture
def router(monkeypatch):
    registry = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", registry)
    config = Config(
        strategy_router_enabled=True, strategy_router_extension="fakes", strategy_router_default_groups=("suite",)
    )
    instance = Router(registry, RulesExtension(), TaskStore(config))
    monkeypatch.setattr(lifecycle, "runtime", instance)
    return instance
