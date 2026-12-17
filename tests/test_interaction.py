from typing import Annotated

from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.matcher import matchers
from nonebot.params import ArgPlainText, Received

from nonebot_plugin_strategy_router import (
    cancel_task,
    dispatch,
    forget_tasks,
    get_active_task,
    list_tasks,
    on_route,
    pause_task,
    resume_task,
)


async def test_native_continuation(router, bot, event):
    before = sum(map(len, matchers.values()))
    seen = []

    async def starts(event: Event):
        return event.get_plaintext() == "start"

    route = on_route("demo", "demo", rule=starts, accepts={"text", "file"}, affinity="sticky")

    @route.handle()
    async def start():
        seen.append("start")

    @route.got("city", prompt="city?")
    async def city(value: Annotated[str, ArgPlainText("city")]):
        if value == "bad":
            await route.reject_arg("city", "retry")
        seen.append(value)
        await route.send("upload")

    @route.receive("document")
    async def document(value: Annotated[Event, Received("document")]):
        seen.append(value)
        await route.pause("more?")

    @route.handle()
    async def finish(event: Event):
        await route.finish(event.get_plaintext())

    router.registry.freeze()
    file = event([MessageSegment("file", {"name": "example.csv"})])
    turns = []
    for current, reply in zip(
        [event("start"), event("bad"), event("LA"), file, event("last")],
        ["city?", "retry", "upload", "more?", "last"],
        strict=True,
    ):
        result = await dispatch(bot, current, send=True)
        assert result.accepted and result.message == reply and result.delivery == "sent"
        turns.append(result.task_id)
    assert len(set(turns)) == 1 and seen == ["start", "LA", file] and seen[-1] is file
    assert sum(map(len, matchers.values())) == before and not router.tasks.interactions.saved


async def test_stacked_got_pause_resume_and_cancel(router, bot, event):
    route = on_route("demo", "demo", affinity="sticky")

    @route.got("a", prompt="first")
    @route.got("b", prompt="second")
    async def both(a: Annotated[str, ArgPlainText("a")], b: Annotated[str, ArgPlainText("b")]):
        return a + b

    first = await dispatch(bot, event())
    assert first.message == "first" and first.status == "need_input"
    assert (await pause_task(bot, event())).status == "paused"
    assert not await get_active_task(bot, event())
    assert (await resume_task(bot, event(), first.task_id)).status == "resumed"
    assert (await dispatch(bot, event("red"))).message == "second"
    assert (await dispatch(bot, event("blue"))).message == "redblue"
    assert (await dispatch(bot, event(), route_id="demo")).message == "first"
    assert (await cancel_task(bot, event())).status == "cancelled"
    assert not router.tasks.interactions.saved
    prompt = await forget_tasks(bot, event())
    assert (await forget_tasks(bot, event(), token="invalid")).status == "expired"
    assert await list_tasks(bot, event())
    assert (await forget_tasks(bot, event(), token=prompt.token)).status == "forgotten"
    assert not await list_tasks(bot, event())
    assert (await forget_tasks(bot, event(), token=prompt.token)).status == "expired"


async def test_restart_never_replays_handler(router, bot, event):
    route = on_route("form", "form")
    calls = []

    @route.handle()
    async def once():
        calls.append(1)

    @route.got("a", prompt="first")
    async def answer():
        await route.finish("done")

    assert (await dispatch(bot, event())).message == "first"
    router.tasks.interactions.saved.clear()
    assert (await dispatch(bot, event("answer"))).status == "expired"
    assert calls == [1]


async def test_reconciled_unknown_cannot_resume_wait(router, bot, event):
    from nonebot_plugin_strategy_router.storage.outbox import reconcile

    route = on_route("form", "form", affinity="sticky")
    calls = []

    @route.got("city", prompt="city?")
    async def answer():
        calls.append(1)

    bot.send.side_effect = TimeoutError
    first = await dispatch(bot, event(), send=True)
    assert first.delivery == "unknown"
    assert await reconcile(router.store, first.turn_id, delivered=True)
    assert (await dispatch(bot, event("answer"))).status == "expired"
    assert not calls and not router.tasks.interactions.saved
    assert (await resume_task(bot, event(), first.task_id)).status == "expired"


async def test_completed_task_is_not_manually_reopened(router, bot, event):
    route = on_route("form", "form")

    @route.handle()
    async def finish():
        await route.finish("done")

    first = await dispatch(bot, event())
    assert (await resume_task(bot, event(), first.task_id)).status == "completed"
