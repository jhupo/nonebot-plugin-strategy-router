from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.message import handle_event
from tarina.lang import lang

from nonebot_plugin_strategy_router import RouteResult, lifecycle
from nonebot_plugin_strategy_router.commands import command
from nonebot_plugin_strategy_router.i18n import msg


@pytest.mark.parametrize(
    "text",
    [
        "status cancel",
        "cancel status",
        "cancel cancel",
        "new new",
        "resume",
        "resume abcdef extra",
        "resume abcdef resume 123456",
        "forget yes forget no",
        "forget maybe",
        "forget yes cancel",
        "-- cancel",
        "cancel --help",
    ],
)
async def test_invalid_controls_have_no_side_effects(make, bot, event, monkeypatch, text):
    router = make()
    monkeypatch.setattr(lifecycle, "runtime", router)
    monkeypatch.setattr(router.tasks, "immediate", AsyncMock())
    monkeypatch.setattr(router.scheduler, "run", AsyncMock())
    raw = f"/route {text}"
    await handle_event(bot, event(raw))
    assert bot.send.await_count == 1
    assert bot.send.await_args.args[1] == command.get_help()
    result = await router.dispatch(bot, event(raw), command=True)
    assert result.status == "invalid" and result.message == command.get_help()
    router.tasks.immediate.assert_not_awaited()
    router.scheduler.run.assert_not_awaited()
    assert not router.provider.calls


async def test_attachment_cannot_turn_into_a_control(make, bot, event, monkeypatch):
    router = make()
    monkeypatch.setattr(lifecycle, "runtime", router)
    raw = Message([MessageSegment.text("/route cancel"), MessageSegment.image("sample")])
    await handle_event(bot, event(raw))
    assert bot.send.await_count == 1 and bot.send.await_args.args[1] == command.get_help()
    assert (await router.dispatch(bot, event(raw), command=True)).status == "invalid"
    assert not router.provider.calls


async def test_assign_injects_task_and_confirmation(make, bot, event, monkeypatch):
    async def handle(message):
        return RouteResult("working", "working")

    router = make(({"route_id": "demo", "affinity": "sticky"}, handle))
    monkeypatch.setattr(lifecycle, "runtime", router)
    task = await router.dispatch(bot, event("demo"))
    key = task.task_id[:10]
    for action, expected in [
        ("tasks", key),
        ("new", msg.command.new()),
        (f"resume {key}", msg.task.resumed(route="demo")),
        ("status", key),
        ("forget", msg.prompt.forget()),
        ("forget no", msg.prompt.declined()),
        ("status", key),
        ("cancel", msg.task.cancelled()),
    ]:
        bot.send.reset_mock()
        await handle_event(bot, event(f"/route {action}"))
        assert bot.send.await_count == 1 and expected in bot.send.await_args.args[1], action
    assert len(router.provider.calls) == 1


async def test_help_follows_host_locale_and_permissions(make, bot, event, monkeypatch):
    router = make()
    monkeypatch.setattr(lifecycle, "runtime", router)
    previous = lang.current
    try:
        for locale in ("zh-CN", "en-US"):
            lang.select(locale)
            bot.send.reset_mock()
            await handle_event(bot, event("/route --help"))
            assert bot.send.await_count == 1
            help_text = bot.send.await_args.args[1]
            assert msg.help.resume(locale) in help_text and msg.help.forget(locale) in help_text
            assert "task_id" in help_text and "answer" in help_text
        bot.send.reset_mock()
        await handle_event(bot, event("/route", user=999))
        assert not bot.send.await_count
    finally:
        lang.select(previous)
    assert not router.provider.calls
