from unittest.mock import AsyncMock

from nonebot.adapters.onebot.v11 import GroupUploadNoticeEvent, Message, MessageSegment
from nonebot.message import handle_event

from nonebot_plugin_strategy_router import RouteResult, lifecycle


async def test_framework_gateways(make, event, bot, monkeypatch):
    seen = []

    async def handler(msg):
        seen.append(msg)
        return "ok"

    r = make(("weather", handler))
    monkeypatch.setattr(lifecycle, "runtime", r)
    cmd = event("weather forecast")
    await handle_event(bot, cmd)
    assert len(seen) == 1 and seen[0] is cmd.message
    assert r.provider.calls[0][0].text == "weather forecast"
    await handle_event(bot, event("/other search"))
    await handle_event(bot, event("/route status"))
    assert len(seen) == 1 and bot.send.await_count == 2
    await handle_event(bot, event("Hangzhouweather"))
    assert len(seen) == 2 and bot.send.await_count == 3
    ignored = event("not directed")
    ignored.to_me = False
    await handle_event(bot, ignored)
    assert len(seen) == 2


async def test_notice(make, event, bot):
    bot.get_group_info = AsyncMock(return_value={})
    bot.get_group_member_info = AsyncMock(return_value={"role": "member"})
    notice = GroupUploadNoticeEvent(
        time=1,
        self_id=42,
        post_type="notice",
        notice_type="group_upload",
        group_id=3,
        user_id=101,
        file={"id": "1", "name": "test", "size": 3, "busid": 1},
    )
    seen = []

    async def handle(e):
        seen.append(e)
        return RouteResult("ok")

    r = make(({"route_id": "files", "event_types": ["notice"]}, handle))
    assert (await r.dispatch(bot, notice)).status == "invalid"
    assert (await r.dispatch(bot, notice, route_id="files")).status == "invalid"
    first = await r.dispatch(bot, notice, route_id="files", event_id="one", send=True)
    assert first.status == "done", (first, r.metrics.counts)
    assert (await r.dispatch(bot, notice, route_id="files", event_id="one")).status == "duplicate"
    assert seen == [notice] and not r.provider.calls and not bot.send.await_count


async def test_command_boundaries_and_native_files(make, event, bot, monkeypatch):
    seen = []

    async def handle(message, *, ctx):
        seen.append((message, ctx.text))
        return "ok"

    r = make(({"route_id": "demo", "accepts": ["file", "text"]}, handle))
    monkeypatch.setattr(lifecycle, "runtime", r)
    for text in ("/ai status", "/routeXYZ", "/other search"):
        await handle_event(bot, event(text))
    assert not bot.send.await_count
    for text in (
        "/route",
        "/route weather",
        "/route status extra",
        "/route -- cancel",
        "/route new cancel",
    ):
        await handle_event(bot, event(text))
    assert not seen and not r.provider.calls
    e = event(
        Message(
            [MessageSegment.text("analyze  "), MessageSegment("file", {"name": "private-file"})]
        )
    )
    await handle_event(bot, e)
    assert len(seen) == 1 and seen[0][0] is e.message
    assert seen[0][1] == "analyze" and "private-file" not in str(r.provider.calls)


async def test_control_commands_do_not_reach_sticky_handler(make, event, bot, monkeypatch):
    seen = []

    async def handle(message, *, ctx):
        seen.append(ctx.task_id)
        return RouteResult("ok", "working")

    router = make(({"route_id": "demo", "affinity": "sticky"}, handle))
    monkeypatch.setattr(lifecycle, "runtime", router)
    for text in (
        "first",
        "/route status",
        "/ping",
        "/route query",
        "/route new text",
        "/route -- cancel",
        "next",
    ):
        await handle_event(bot, event(text))
    assert len(router.provider.calls) == 1 and len(seen) == 2 and seen[0] == seen[1]
    await handle_event(bot, event("/route new"))
    assert len(router.provider.calls) == 1 and len(seen) == 2
    await handle_event(bot, event("second"))
    assert len(router.provider.calls) == 2 and len(seen) == 3 and seen[2] != seen[1]
    await handle_event(bot, event("/route cancel"))
    assert bot.send.await_args.args[1] == "Current request cancelled."


async def test_api_excludes_commands(make, bot, event):
    async def handler(msg):
        raise AssertionError

    r = make(("demo", handler))
    for text in (
        "/route weather",
        "/route -- cancel",
        "/route new extra",
        "/route invalid",
        "/other",
    ):
        assert (await r.dispatch(bot, event(text))).status == "ignored"
        assert (await r.dispatch(bot, event(text), command=True)).status == "invalid"
    assert not r.provider.calls


async def test_platform_message_id_reused_by_another_user(make, event, bot, monkeypatch):
    r = make()
    monkeypatch.setattr(lifecycle, "runtime", r)
    await handle_event(bot, event("/route status", user=101, mid=505))
    await handle_event(bot, event("/route cancel", user=102, mid=505))
    assert [call.args[1] for call in bot.send.await_args_list] == [
        "No tasks are available.",
        "There is no active task to cancel.",
    ]
