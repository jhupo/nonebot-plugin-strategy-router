"""Exercise the database owner fence across independent Python interpreters."""

import asyncio
import multiprocessing


def contend(url, owner, barrier, results):
    import conftest  # noqa: F401 - initialize NoneBot in the spawned interpreter
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from nonebot_plugin_strategy_router import Config
    from nonebot_plugin_strategy_router.errors import Rejected
    from nonebot_plugin_strategy_router.router.scope import Identity
    from nonebot_plugin_strategy_router.storage import TaskStore, queue

    async def run():
        engine = create_async_engine(url)
        store = TaskStore(Config(), session=async_sessionmaker(engine))
        identity = Identity(owner, owner, True, actor=owner)
        try:
            await store.ensure(owner)
            barrier.wait(timeout=20)
            await queue.admit(store, identity, buffered=True, bucket="a" * 64, owner=owner)
        except Rejected as exc:
            results.put(exc.status)
        else:
            results.put("admitted")
        finally:
            await engine.dispose()

    asyncio.run(run())


async def test_single_owner_across_processes(db):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    children = [ctx.Process(target=contend, args=(str(db.url), owner, barrier, results)) for owner in ("one", "two")]
    for child in children:
        child.start()
    try:
        for child in children:
            await asyncio.to_thread(child.join, 40)
            assert child.exitcode == 0
        assert sorted(results.get(timeout=2) for _ in children) == ["admitted", "batch_owner"]
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join()
        results.close()
