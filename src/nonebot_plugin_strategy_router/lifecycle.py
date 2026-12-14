import asyncio

from nonebot import get_driver

from .events.permission import declare_nodes
from .matcher import registry
from .providers.loader import load_provider
from .router import Router
from .services.recovery import maintain
from .storage import TaskStore

runtime: Router | None = None


def install(config):
    declare_nodes()
    if not config.strategy_router_enabled:
        return
    if config.strategy_router_entry != "api_only":
        from . import commands

        commands.setup(config)
    if config.strategy_router_entry == "mention":
        from .events import messages

        messages.setup(config)
    driver = get_driver()

    @driver.on_startup
    async def startup():
        global runtime
        registry.freeze()
        store = TaskStore(config)
        await store.check()
        provider = load_provider(config)
        try:
            await provider.startup()
            runtime = Router(config, registry, provider, store)
            runtime.recovery = asyncio.create_task(maintain(runtime))
        except BaseException:
            await provider.aclose()
            raise

    @driver.on_shutdown
    async def shutdown():
        global runtime
        router, runtime = runtime, None
        if router:
            await router.aclose()
