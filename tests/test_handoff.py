"""Acceptance tests for control-plane handoff, resource ownership, and non-blocking execution."""

import asyncio
from typing import Annotated

from nonebot.adapters import Bot, Event
from nonebot.params import Depends

from nonebot_plugin_strategy_router import RouteContext, on_route


async def test_long_running_handler_outlives_turn_timeout_and_releases_scheduler(make, bot, event):
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    done_count = 0

    async def slow(b: Bot, e: Event, ctx: RouteContext):
        nonlocal done_count
        started.set()
        await release.wait()
        await b.send(e, f"done:{ctx.route_id}")
        done_count += 1
        if done_count == 2:
            finished.set()

    router = make(
        ({"route_id": "slow", "description": "Slow"}, slow),
        strategy_router_extension_timeout_seconds=0.2,
        strategy_router_turn_timeout_seconds=0.3,
        strategy_router_concurrency=1,
    )

    first = await router.dispatch(bot, event("Slow"))
    assert first.status == "dispatched" and first.accepted is True and first.route_id == "slow"
    await asyncio.wait_for(started.wait(), timeout=1)

    # Scheduler slot and session lease are already released while the first handler is still blocked.
    assert not router.scheduler.running
    assert router.scheduler.slots._value == 1

    # Exceed turn_timeout; the background handler must NOT be killed by the router.
    await asyncio.sleep(0.4)
    assert not finished.is_set()

    # Same user can submit a second turn immediately without being blocked by the first handler.
    second = await router.dispatch(bot, event("Slow"))
    assert second.status == "dispatched" and second.accepted is True

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1)
    await router.aclose()
    assert bot.send.await_count == 2


async def test_per_candidate_dependency_stack_ownership(router, bot, event):
    events = []
    handler_started = asyncio.Event()
    handler_release = asyncio.Event()

    def make_dep(name: str):
        async def dep():
            events.append(f"enter:{name}")
            try:
                yield name
            finally:
                events.append(f"exit:{name}")

        return dep

    async def winner_rule(val: Annotated[str, Depends(make_dep("winner"))]) -> bool:
        return True

    async def loser_rule(val: Annotated[str, Depends(make_dep("loser"))]) -> bool:
        return True

    winner = on_route("a", "Winner", rule=winner_rule)
    loser = on_route("b", "Loser", rule=loser_rule)

    @winner.handle()
    async def winner_handler(ctx: RouteContext):
        events.append("handler:start")
        handler_started.set()
        await handler_release.wait()
        events.append("handler:end")

    @loser.handle()
    async def loser_handler():
        events.append("loser:should_not_run")

    router.registry.freeze()
    result = await router.dispatch(bot, event("Winner"))
    assert result.status == "dispatched" and result.route_id == "a"
    await asyncio.wait_for(handler_started.wait(), timeout=1)

    # Loser dependency was closed in the control plane; winner dependency stays alive until handler finishes.
    assert "exit:loser" in events
    assert "exit:winner" not in events
    assert "loser:should_not_run" not in events

    handler_release.set()
    await asyncio.gather(*tuple(router._running_handlers))
    assert events[-2:] == ["handler:end", "exit:winner"]


async def test_native_multiple_send_and_finish_without_staging_limit(router, bot, event):
    done = asyncio.Event()
    route = on_route("demo", "Demo")

    @route.handle()
    async def handle():
        await route.send("step 1")
        await route.send("step 2")
        done.set()
        await route.finish("step 3")

    router.registry.freeze()
    result = await router.dispatch(bot, event("Demo"))
    assert result.status == "dispatched" and result.message is None
    await asyncio.wait_for(done.wait(), timeout=1)
    await asyncio.gather(*tuple(router._running_handlers))
    sent = [str(call.kwargs["message"]) for call in bot.send.await_args_list]
    assert sent == ["step 1", "step 2", "step 3"]


async def test_aclose_cancels_running_handlers_and_runs_cleanup(router, bot, event):
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def dep():
        try:
            yield "resource"
        finally:
            cleaned.set()

    async def rule(r: Annotated[str, Depends(dep)]) -> bool:
        return True

    route = on_route("work", "Work", rule=rule)

    @route.handle()
    async def work():
        started.set()
        await asyncio.sleep(60)

    router.registry.freeze()
    result = await router.dispatch(bot, event("Work"))
    assert result.status == "dispatched"
    await asyncio.wait_for(started.wait(), timeout=1)

    await router.aclose()
    assert cleaned.is_set()
    assert not router._running_handlers


async def test_aclose_waits_for_pre_start_cancellation_cleanup(router, bot, event):
    cleaned = asyncio.Event()

    async def dep():
        try:
            yield "resource"
        finally:
            await asyncio.sleep(0.05)
            cleaned.set()

    async def rule(r: Annotated[str, Depends(dep)]) -> bool:
        return True

    route = on_route("work", "Work", rule=rule)

    @route.handle()
    async def work():
        await asyncio.sleep(60)

    router.registry.freeze()
    result = await router.dispatch(bot, event("Work"))
    assert result.status == "dispatched"
    # Immediately close before the spawned handler coroutine gets scheduled.
    await router.aclose()
    assert cleaned.is_set()
    assert not router._running_handlers and not router._cleanup_tasks


async def test_has_work_cancel_works_after_unbinding(router, bot, group):
    from nonebot_plugin_strategy_router.router.binding import Access, bind, save_group
    from nonebot_plugin_strategy_router.router.scope import Source
    from nonebot_plugin_strategy_router.storage import queue

    on_route("demo", "demo")
    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "desk", ["demo"])
    await bind(router, src, [])
    ev = group("demo")
    access = Access(bot, ev, router.store)
    assert await access.authenticate()
    await queue.admit(router.store, access.identity)
    result = await router.dispatch(bot, group("cancel"), operation="cancel")
    assert result.status == "cancelled"
