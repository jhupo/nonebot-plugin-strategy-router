import asyncio

from .config import plugin_config
from .extension import load_extension
from .matcher import registry
from .router import Router
from .runtime.log import timed
from .runtime.recovery import maintain
from .storage import TaskStore

runtime: Router | None = None


async def startup() -> None:
    global runtime
    with timed("lifecycle", step="startup") as startup_log:
        registry.freeze()
        store = TaskStore(plugin_config)
        startup_log["step"] = "storage"
        await store.check()
        startup_log["step"] = "extension"
        extension = load_extension(plugin_config.strategy_router_extension)
        try:
            await extension.on_startup()
            runtime = Router(registry, extension, store)
            runtime.recovery = asyncio.create_task(maintain(runtime))
            startup_log.update(
                result="ready",
                step="startup",
                entries=plugin_config.strategy_router_builtin_plugins,
                extension=type(extension).__name__,
                route_count=len(registry.snapshot()),
                images_enabled=plugin_config.strategy_router_enable_images,
                concurrency=plugin_config.strategy_router_concurrency,
            )
        except BaseException:
            await extension.on_shutdown()
            raise


async def shutdown() -> None:
    global runtime
    router, runtime = runtime, None
    if router:
        with timed("lifecycle", step="shutdown") as log:
            await router.aclose()
            log["result"] = "stopped"
