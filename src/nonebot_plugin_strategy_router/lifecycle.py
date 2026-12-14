import asyncio

from nonebot import logger

from .config import plugin_config as config
from .matcher import registry
from .providers.loader import load_provider
from .router import Router
from .services.recovery import maintain
from .storage import TaskStore

runtime: Router | None = None


async def startup() -> None:
    global runtime
    registry.freeze()
    store = TaskStore(config)
    await store.check()
    provider = load_provider(config)
    try:
        await provider.startup()
        runtime = Router(config, registry, provider, store)
        runtime.recovery = asyncio.create_task(maintain(runtime))
        logger.info(
            "strategy-router ready entry={} provider={} routes={}",
            config.strategy_router_entry,
            type(provider).__name__,
            len(registry.snapshot()),
        )
    except BaseException:
        await provider.aclose()
        raise


async def shutdown() -> None:
    global runtime
    router, runtime = runtime, None
    if router:
        await router.aclose()
        logger.info("strategy-router stopped")
