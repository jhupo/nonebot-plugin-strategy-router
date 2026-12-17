import asyncio
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageSegment
from nonebot.message import handle_event

from nonebot_plugin_strategy_router import (
    RouteContext,
    RouteDecision,
    RouteResult,
    get_active_task,
    load_builtin_plugin,
    on_route,
)
from nonebot_plugin_strategy_router.router.binding import bind, save_group
from nonebot_plugin_strategy_router.router.scope import Source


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


async def test_filter_before_rules_and_intersect(router, bot, group):
    router.config.strategy_router_default_groups = ()
    seen = []

    async def forbidden():
        pytest.fail("closed route evaluated")

    async def reply(ctx: RouteContext):
        seen.append(ctx.route_id)
        return "done"

    for i in range(100):
        on_route(f"tool{i}", f"tool{i}", rule=forbidden if i >= 3 else None, handlers=[reply])
    source = await Source.resolve("default", bot, group())
    assert not (await router.dispatch(bot, group())).accepted
    await save_group(router, source, "dev", ["tool0", "tool1"])
    await save_group(router, source, "base", ["tool1", "tool2"])
    await bind(router, source, ["base", "dev"])
    await router.dispatch(bot, group("tool0"))
    assert len(router.extension.calls[0][1]) == 3
    await bind(router, source, ["base"], user="103")
    assert {s.route_id for s in await router.list_routes(bot, group())} == {"tool1", "tool2"}
    assert (await router.dispatch(bot, group(), route_id="tool0")).status == "denied"
    assert not await router.list_routes(bot, group(scene=12))
    await bind(router, source, [])
    assert not (await router.dispatch(bot, group())).accepted
    assert seen == ["tool0"]


async def test_shared_collaboration_and_ownership(router, bot, group):
    seen = []
    route = on_route("report", "report", shareable=True, accepts={"text", "file"})

    @route.handle()
    async def report(ctx: RouteContext):
        seen.append(ctx)
        return (
            RouteResult("file?", "need_input", missing=("file",)) if not ctx.history else RouteResult("ok", "working")
        )

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "desk", ["report"], mode="direct")
    await bind(router, src, ["desk"], conversation="shared")
    first = await router.dispatch(bot, group())
    assert first.status == "need_input"
    for operation in ("cancel", "pause", "forget"):
        assert (await router.dispatch(bot, group(user=104), operation=operation)).status == "denied"
    second = await router.dispatch(bot, group([MessageSegment("file", {})], user=104))
    third = await router.dispatch(bot, group("east?", user=105))
    assert first.task_id == second.task_id == third.task_id and len(seen) == 3
    assert len(seen[-1].scene_history) == 2 and not router.extension.calls
    assert (await router.dispatch(bot, group(), operation="cancel")).status == "cancelled"
    await bind(router, src, ["desk"], conversation="personal")
    await bind(router, src, ["desk"], conversation="shared")
    assert (await router.dispatch(bot, group())).task_id != first.task_id and not seen[-1].scene_history


async def test_hybrid_and_dedupe(router, bot, group):
    seen = []
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply(ctx: RouteContext):
        seen.append(ctx)
        return RouteResult("ok", "working")

    source = await Source.resolve("default", bot, group())
    await save_group(router, source, "group", ["demo"], mode="direct")
    await bind(router, source, ["group"], conversation="hybrid")
    first = group("original")
    a = await router.dispatch(bot, first)
    b = await router.dispatch(bot, group(user=104))
    assert a.task_id != b.task_id and not seen[-1].history
    assert seen[-1].scene_history[0]["text"] == "original"
    await asyncio.gather(*(router.dispatch(bot, group(user=u)) for u in (105, 106)))
    await router.dispatch(bot, group(user=107))
    assert len(seen[-1].scene_history) == 4
    await bind(router, source, ["group"], conversation="shared")
    assert (await router.dispatch(bot, first)).status == "duplicate"


async def test_non_owner_cannot_consume_native_wait(router, bot, group):
    form = on_route("form", "form", shareable=True, affinity="sticky")

    @form.got("city", prompt="which city?")
    async def finish():
        await form.finish("ok")

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "one", ["form"], mode="direct")
    await bind(router, src, ["one"], conversation="shared")
    assert (await router.dispatch(bot, group())).status == "need_input"
    assert (await router.dispatch(bot, group(user=104))).status == "held"
    assert (await router.dispatch(bot, group())).message == "ok"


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
    assert bot.send.await_args.args[1] == "routed" and not router.extension.calls


async def test_revised_group_invalidates_preview_and_active_task(router, bot, group):
    src = await Source.resolve("default", bot, group())

    async def handle(ctx: RouteContext):
        if ctx.history:
            return RouteResult("outside", "out_of_scope")
        return RouteResult(ctx.route_id, "working")

    for key in ("first", "second"):
        on_route(key, key, handlers=[handle])
    await save_group(router, src, "single", ["first"], mode="direct")
    await bind(router, src, ["single"])
    version, _, _ = await bind(router, src, ["single"], preview=True)
    first = await router.dispatch(bot, group())
    assert first.message == "first"
    assert (await router.dispatch(bot, group())).status == "no_match"
    await save_group(router, src, "single", ["second"], mode="direct")
    with pytest.raises(ValueError, match="changed"):
        await bind(router, src, ["single"], expected=version)
    second = await router.dispatch(bot, group())
    assert second.message == "second" and second.task_id != first.task_id
    assert not router.extension.calls


async def test_shared_context_stays_local(router, bot, group):
    router.config.strategy_router_history_turns = 3
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply():
        return RouteResult("private reply", "working", summary="private summary")

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "team", ["demo"])
    await bind(router, src, ["team"], conversation="shared")
    await router.dispatch(bot, group("demo"))
    await router.dispatch(bot, group("demo", user=104))
    state, options = router.extension.calls[-1]
    assert not state.history and not state.summary
    assert [item.action for item in options.values()] == ["continue"]


async def test_hybrid_history_clear_and_rebind(router, bot, group):
    from nonebot_plugin_strategy_router.builtins.plugins.manage import run

    source = await Source.resolve("default", bot, group(user=101))
    seen = []
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply(ctx: RouteContext):
        seen.append(ctx)
        return RouteResult("ok", "working")

    for name in ("a", "b"):
        await save_group(router, source, name, ["demo"], mode="direct")
    await bind(router, source, ["a"], conversation="hybrid")
    first = await router.dispatch(bot, group())
    await router.dispatch(bot, group(user=104))
    assert seen[-1].scene_history
    prompt = await run(router, source, "clear-history", (), {})
    token = prompt.split("confirm ")[1].split()[0]
    await run(router, source, "confirm", (token,), {})
    second = await router.dispatch(bot, group())
    assert first.task_id == second.task_id and seen[-1].history and not seen[-1].scene_history
    for name in ("b", "a"):
        await bind(router, source, [name], conversation="hybrid")
    third = await router.dispatch(bot, group())
    assert third.task_id != first.task_id and not seen[-1].scene_history


async def test_revoke_before_delivery(router, bot, group, monkeypatch):
    src = await Source.resolve("default", bot, group())
    route = on_route("demo", "demo")

    @route.handle()
    async def reply():
        return "sensitive"

    await save_group(router, src, "one", ["demo"], mode="direct")
    await bind(router, src, ["one"])
    commit = router.store.commit

    async def revoke(*args, **kwargs):
        await commit(*args, **kwargs)
        await bind(router, src, [])

    monkeypatch.setattr(router.store, "commit", revoke)
    assert (await router.dispatch(bot, group(), send=True)).delivery == "cancelled"
    bot.send.assert_not_awaited()


async def test_completed_shared_route_is_not_required_for_new_work(router, bot, group, monkeypatch):
    src = await Source.resolve("default", bot, group())

    async def handler(ctx: RouteContext):
        assert not ctx.history and not ctx.scene_history
        return ctx.route_id

    for key in ("alpha", "beta"):
        on_route(key, key, shareable=True, handlers=[handler])
    await save_group(router, src, "both", ["alpha", "beta"])
    await save_group(router, src, "limited", ["beta"])
    await bind(router, src, ["both"], conversation="shared")
    await bind(router, src, ["limited"], user="104")
    first = await router.dispatch(bot, group("alpha"))
    assert (await router.dispatch(bot, group(user=104), operation="pause")).status == "denied"
    with monkeypatch.context() as patch:
        patch.setattr(router.extension, "select", AsyncMock(return_value=RouteDecision.no_match()))
        assert (await router.dispatch(bot, group("unknown", user=104))).status == "no_match"
    assert (await get_active_task(bot, group())).task_id == first.task_id
    second = await router.dispatch(bot, group("beta", user=104))
    assert first.message == "alpha" and second.message == "beta" and first.task_id != second.task_id
    state, options = router.extension.calls[-1]
    assert state.status is None and [(c.action, c.description) for c in options.values()] == [("new", "beta")]


async def test_direct_rechecks_rule_after_completion(router, bot, group):
    from nonebot.adapters import Event

    async def eligible(event: Event):
        return event.get_plaintext() != "skip"

    route = on_route("demo", "demo", rule=eligible, shareable=True)

    @route.handle()
    async def reply(ctx: RouteContext):
        return str(len(ctx.history))

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "one", ["demo"], mode="direct")
    await bind(router, src, ["one"], conversation="shared")
    a = await router.dispatch(bot, group())
    assert (await router.dispatch(bot, group("skip"))).status == "no_match"
    b = await router.dispatch(bot, group(user=104))
    assert a.message == b.message == "0" and a.task_id != b.task_id
    assert not router.extension.calls


async def test_closed_scene_control_messages_pass_through(router, bot, group):
    from sqlalchemy import select

    from nonebot_plugin_strategy_router.storage.models import Turn

    router.config.strategy_router_default_groups = ()
    for text in (
        "list tasks",
        "show current task",
        "cancel current task",
        "start new task",
        "resume last task",
        "forget tasks",
    ):
        await handle_event(bot, group(text))
    bot.send.assert_not_awaited()
    async with router.store.tx() as db:
        assert not await db.scalar(select(Turn.id))


async def test_ambient_chat_preserves_confirmation(router, bot, group):
    on_route("demo", "demo", shareable=True)
    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "team", ["demo"])
    await bind(router, src, ["team"], conversation="shared", trigger="all")
    ask = await router.dispatch(bot, group(user=101), operation="forget")
    for user in (104, 101):
        result = await router.dispatch(bot, group("yes", user=user, directed=False), automatic=True, send=True)
        assert not result.accepted
    bot.send.assert_not_awaited()
    assert (
        await router.dispatch(bot, group(user=101), operation="forget", choice=(ask.token, "confirm"))
    ).status == "forgotten"


async def test_unbind_preview_uses_target_member_and_inherited_limits(router, bot, group):
    from nonebot_plugin_strategy_router.builtins.plugins.manage import run

    src = await Source.resolve("default", bot, group(user=101))
    for name in ("alpha", "beta", "gamma"):
        on_route(name, name)
    for name, keys in {"all": ["alpha", "beta", "gamma"], "personal": ["alpha", "beta"], "limited": ["alpha"]}.items():
        await save_group(router, src, name, keys)
    await bind(router, src, ["all"])
    await bind(router, src, ["personal"], private_user="104")
    await bind(router, src, ["limited"], user="104")
    prompt = await run(router, src, "unbind", (), {"user": "104"})
    assert "auto: alpha → personal / mention / auto: alpha, beta" in prompt and "gamma" not in prompt
    token = prompt.split("confirm ")[1].split()[0]
    await bind(router, src, ["all"], private_user="104")
    with pytest.raises(ValueError, match="changed"):
        await run(router, src, "confirm", (token,), {})
    assert [s.route_id for s in await router.list_routes(bot, group(user=104))] == ["alpha"]


async def test_completed_owner_cannot_cancel_another_members_new_turn(router, bot, group):
    started = asyncio.Event()
    route = on_route("demo", "demo", shareable=True)

    @route.handle()
    async def reply(ctx: RouteContext):
        if ctx.text == "second":
            started.set()
            await asyncio.Event().wait()
        return "complete"

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "team", ["demo"], mode="direct")
    await bind(router, src, ["team"], conversation="shared")
    assert (await router.dispatch(bot, group())).status == "done"
    async with asyncio.timeout(5):
        work = asyncio.create_task(router.dispatch(bot, group("second", user=104)))
        await started.wait()
        assert (await router.dispatch(bot, group(), operation="cancel")).status == "denied"
        assert (await router.dispatch(bot, group(user=104), operation="cancel")).status == "cancelled"
        assert (await work).status == "cancelled"


async def test_binding_change_during_handler_aborts_commit(router, bot, group):
    from sqlalchemy import select

    from nonebot_plugin_strategy_router.storage.models import Task

    started, release = asyncio.Event(), asyncio.Event()
    route = on_route("demo", "demo")

    @route.handle()
    async def reply():
        started.set()
        await release.wait()
        return "stale"

    src = await Source.resolve("default", bot, group())
    await save_group(router, src, "team", ["demo"], mode="direct")
    await bind(router, src, ["team"])
    async with asyncio.timeout(5):
        work = asyncio.create_task(router.dispatch(bot, group(), send=True))
        await started.wait()
        await bind(router, src, [])
        release.set()
        assert (await work).status == "cancelled"
    bot.send.assert_not_awaited()
    async with router.store.tx() as db:
        assert not await db.scalar(select(Task.id))


async def test_parallel_scenes_do_not_hold_a_namespace_lock_while_executing(router, bot, group):
    barrier = asyncio.Barrier(4)
    route = on_route("demo", "demo")

    @route.handle()
    async def reply():
        await barrier.wait()
        return "done"

    async with asyncio.timeout(6):
        results = await asyncio.gather(*(router.dispatch(bot, group(scene=i)) for i in range(50, 54)))
    assert all(r.status == "done" for r in results)
    assert len({r.task_id for r in results}) == 4
