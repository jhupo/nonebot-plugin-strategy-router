import asyncio

from nonebot import logger

from .config import plugin_config
from .extension import load_extension
from .matcher import registry
from .router import Router
from .runtime.recovery import maintain
from .storage import TaskStore

runtime: Router | None = None


async def startup() -> None:
    global runtime
    registry.freeze()
    store = TaskStore(plugin_config)
    await store.check()
    extension = load_extension(plugin_config.strategy_router_extension)
    try:
        await extension.on_startup()
        runtime = Router(registry, extension, store)
        runtime.recovery = asyncio.create_task(maintain(runtime))
        logger.info(
            "strategy-router ready entry={} provider={} routes={}",
            plugin_config.strategy_router_builtin_plugins,
            type(extension).__name__,
            len(registry.snapshot()),
        )
    except BaseException:
        await extension.on_shutdown()
        raise


async def shutdown() -> None:
    global runtime
    router, runtime = runtime, None
    if router:
        await router.aclose()
        logger.info("strategy-router stopped")
