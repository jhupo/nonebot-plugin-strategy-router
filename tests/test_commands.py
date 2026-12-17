from typing import Annotated
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.message import handle_event
from nonebot.params import EventMessage
from tarina.lang import lang

from nonebot_plugin_strategy_router import RouteResult, lifecycle, load_builtin_plugin
from nonebot_plugin_strategy_router.i18n import msg, t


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
    monkeypatch.setattr(router.tasks, "cancel", AsyncMock())
    monkeypatch.setattr(router.scheduler, "run", AsyncMock())
    raw = f"/route {text}"
    await handle_event(bot, event(raw))
    bot.send.assert_not_awaited()
    router.tasks.cancel.assert_not_awaited()
    router.scheduler.run.assert_not_awaited()
    assert not router.extension.calls


async def test_attachment_cannot_turn_into_a_control(make, bot, event, monkeypatch):
    router = make()
    monkeypatch.setattr(lifecycle, "runtime", router)
    raw = Message([MessageSegment.text("cancel current task"), MessageSegment.image("sample")])
    await handle_event(bot, event(raw))
    assert bot.send.await_count == 1
    assert bot.send.await_args.args[1] == msg.route.no_match()
    assert not router.extension.calls


async def test_assign_injects_task_and_confirmation(make, bot, event, monkeypatch):
    async def handle(message: Annotated[Message, EventMessage()]):
        return RouteResult("working", "working")

    router = make(({"route_id": "demo", "affinity": "sticky"}, handle))
    monkeypatch.setattr(lifecycle, "runtime", router)
    task = await router.dispatch(bot, event("demo"))
    key = task.task_id[:10]
    for action, expected in [
        ("list tasks", key),
        ("start new task", msg.task.suspended()),
        ("resume last task", msg.task.resumed(route="demo")),
        ("show current task", key),
        ("forget tasks", msg.prompt.forget()),
        ("no", msg.prompt.declined()),
        ("show current task", key),
        ("cancel current task", msg.task.cancelled()),
    ]:
        bot.send.reset_mock()
        await handle_event(bot, event(action))
        assert bot.send.await_count == 1 and expected in str(
            bot.send.await_args.kwargs.get("message") or bot.send.await_args.args[1]
        ), action
    assert len(router.extension.calls) == 1


async def test_help_follows_host_locale_and_permissions(make, bot, event, monkeypatch):
    router = make()
    monkeypatch.setattr(lifecycle, "runtime", router)
    load_builtin_plugin("help")
    previous = lang.current
    try:
        for locale in ("zh-CN", "en-US"):
            lang.select(locale)
            bot.send.reset_mock()
            await handle_event(bot, event("/route-help"))
            assert bot.send.await_count == 1
            help_text = bot.send.await_args.kwargs.get("message") or bot.send.await_args.args[1]
            assert t("help.missing") in str(help_text)
        bot.send.reset_mock()
        await handle_event(bot, event("/route", user=999))
        assert not bot.send.await_count
    finally:
        lang.select(previous)
    assert not router.extension.calls
