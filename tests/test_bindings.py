import asyncio

import pytest
from nonebot.message import handle_event

from nonebot_plugin_strategy_router import RouteContext, load_builtin_plugin, on_route
from nonebot_plugin_strategy_router.router.binding import bind, save_group
from nonebot_plugin_strategy_router.router.scope import Source


async def test_filter_before_rules_and_intersect(router, bot, group):
    router.config.strategy_router_default_groups = ()
    seen = []

    async def forbidden():
        pytest.fail("closed route evaluated")

    async def reply(ctx: RouteContext):
        seen.append(ctx.route_id)

    for i in range(100):
        on_route(f"tool{i}", f"tool{i}", rule=forbidden if i >= 3 else None, handlers=[reply])
    source = await Source.resolve("default", bot, group())
    assert not (await router.dispatch(bot, group())).accepted
    await save_group(router, source, "dev", ["tool0", "tool1"])
    await save_group(router, source, "base", ["tool1", "tool2"])
    await bind(router, source, ["base", "dev"])
    await router.dispatch(bot, group("tool0"))
    await asyncio.gather(*tuple(router._running_handlers))
    assert len(router.extension.calls[0][1]) == 3
    await bind(router, source, ["base"], user="103")
    assert {s.route_id for s in await router.list_routes(bot, group())} == {"tool1", "tool2"}
    assert (await router.dispatch(bot, group(), route_id="tool0")).status == "denied"
    assert not await router.list_routes(bot, group(scene=12))
    await bind(router, source, [])
    assert not (await router.dispatch(bot, group())).accepted
    assert seen == ["tool0"]


async def test_hybrid_and_dedupe(router, bot, group):
    seen = []
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply(ctx: RouteContext):
        seen.append(ctx)

    source = await Source.resolve("default", bot, group())
    await save_group(router, source, "group", ["demo"], mode="direct")
    await bind(router, source, ["group"], conversation="hybrid")
    first = group("original")
    a = await router.dispatch(bot, first)
    b = await router.dispatch(bot, group(user=104))
    await asyncio.gather(*tuple(router._running_handlers))
    assert a.task_id != b.task_id and not seen[-1].history
    assert seen[-1].scene_history[0]["text"] == "original"
    await asyncio.gather(*(router.dispatch(bot, group(user=u)) for u in (105, 106)))
    await router.dispatch(bot, group(user=107))
    await asyncio.gather(*tuple(router._running_handlers))
    assert len(seen[-1].scene_history) == 4
    await bind(router, source, ["group"], conversation="shared")
    assert (await router.dispatch(bot, first)).status == "duplicate"


async def test_manage_and_trigger(router, bot, group):
    router.config.strategy_router_default_groups = ()
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply():
        await route.finish("routed")

    load_builtin_plugin("manage")

    async def command(text):
        bot.send.reset_mock()
        await handle_event(bot, group("/router " + text, user=101))
        assert bot.send.await_count == 1
        return str(bot.send.await_args.kwargs.get("message") or bot.send.await_args.args[1])

    await handle_event(bot, group("/router list"))
    assert not bot.send.await_count
    assert "saved" in await command("group create desk demo --mode direct")
    prompt = await command("bind desk --trigger all --conversation shared")
    token = prompt.split("confirm ")[1].split()[0]
    assert "saved" in await command("confirm " + token)
    assert "shared / all / direct: demo" in await command("show")
    bot.send.reset_mock()
    await handle_event(bot, group(directed=False))
    await asyncio.gather(*tuple(router._running_handlers))
    assert bot.send.await_args.kwargs["message"] == "routed" and not router.extension.calls
