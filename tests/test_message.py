import asyncio
from typing import Annotated

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.params import EventMessage

from nonebot_plugin_strategy_router import RouteContext
from nonebot_plugin_strategy_router.router.context import capture
from nonebot_plugin_strategy_router.storage.event import decode, encode


async def test_preserve_and_restore(make, event, bot):
    seen = []

    async def handle(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))
        return "ok"

    r = make(({"route_id": "files", "accepts": ["text", "file", "image", "custom"]}, handle))
    raw = Message(
        [
            MessageSegment.text("  compare\n"),
            MessageSegment.at(42),
            MessageSegment("file", {"name": "secret", "url": "https://example.invalid/a"}),
            MessageSegment.text(" two tables "),
            MessageSegment("file", {"name": "secret", "id": "private"}),
            MessageSegment("custom", {"opaque": "secret"}),
        ]
    )
    e = event(raw)
    result = await r.dispatch(bot, e)
    assert result.status == "dispatched"
    await asyncio.gather(*tuple(r._running_handlers))
    assert seen[0][0] is e.message and e.message == raw
    assert [a.index for a in seen[0][1].attachments] == [2, 4, 5]
    assert "secret" not in str(r.extension.calls)
    payload = encode(bot, e, capture(e, bot=bot), True)
    assert decode(bot, payload).message == raw
    assert not encode(bot, e, capture(e, bot=bot), False)


async def test_file_before_question(make, event, bot):
    seen = []

    async def handle(message: Annotated[Message, EventMessage()], *, ctx: RouteContext):
        seen.append((message, ctx))
        return "ok"

    r = make(({"route_id": "files", "accepts": ["text", "file"]}, handle))
    file = event(Message([MessageSegment("file", {"name": "secret"})]))
    assert (await r.dispatch(bot, file)).status == "clarify"
    follow = event("please analyze")
    assert (await r.dispatch(bot, follow)).status == "dispatched"
    await asyncio.gather(*tuple(r._running_handlers))
    assert seen[0][0] is follow.message and seen[0][1].attachments[0].previous
    assert seen[0][1].attachments[0].segment is file.message[0]


async def test_local_only_file_does_not_offer_classification(make, bot, event):
    async def handle(message: Annotated[Message, EventMessage()]):
        raise AssertionError

    router = make(({"route_id": "local", "accepts": ["file"], "context_scope": "local"}, handle))
    e = event(Message([MessageSegment("file", {"name": "file"})]))
    assert (await router.dispatch(bot, e)).status == "incompatible"
    assert not router.extension.calls


def test_stored_event_boundaries(bot, event):
    e = event()
    data = encode(bot, e, capture(e, bot=bot), True)
    assert decode(bot, data).message == e.message
    for override in (
        {"module": "os"},
        {"module": None},
        {"model": []},
        {"event": None},
        {"adapter": "other"},
        {"bot": "unknown"},
        {"model": "Message"},
    ):
        with pytest.raises(ValueError):
            decode(bot, {**data, **override})
    assert encode(object(), e, capture(e, bot=bot), True) is None


@pytest.mark.parametrize("field", ["bot", "adapter", "module", "model"])
def test_snapshot_requires_explicit_identity(bot, event, field):
    e = event()
    data = encode(bot, e, capture(e, bot=bot), True)
    del data[field]
    with pytest.raises(ValueError):
        decode(bot, data)


@pytest.mark.parametrize("metadata", [{}, {"codec": "legacy"}])
def test_legacy_event_is_not_guessed(bot, event, metadata):
    import nonebot
    from nonebot.adapters.onebot.v11 import Adapter, Bot

    bot = Bot(nonebot.get_adapter(Adapter), bot.self_id)
    data = {"group": False, "bot": bot.self_id, "event": event().model_dump(mode="json")}
    with pytest.raises(ValueError):
        decode(bot, {**data, **metadata})


def test_non_adapter_models_are_not_loaded(bot, event):
    e = event()

    class UnrelatedEvent(type(e)):
        pass

    foreign = UnrelatedEvent.model_validate(e.model_dump())
    assert encode(bot, foreign, capture(foreign, bot=bot), True) is None


def test_second_adapter_without_platform_codec():
    from types import SimpleNamespace

    from nonebot.adapters.onebot.v12 import Bot, Message, PrivateMessageEvent

    bot = Bot(SimpleNamespace(get_name=lambda: "OneBot V12"), "42", "test", "test")
    e = PrivateMessageEvent.model_validate(
        {
            "id": "event-1",
            "time": 123456,
            "type": "message",
            "detail_type": "private",
            "sub_type": "friend",
            "self": {"platform": "test", "user_id": "42"},
            "message_id": "test-1",
            "message": Message("weather"),
            "original_message": Message("weather"),
            "alt_message": "weather",
            "user_id": "101",
            "to_me": True,
        }
    )
    data = encode(bot, e, capture(e, bot=bot), True)
    assert data is not None
    restored = decode(bot, data)
    assert type(restored) is PrivateMessageEvent
    assert restored.get_message() == e.get_message()
