import asyncio
import json

import httpx
import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.adapters.onebot.v11.event import Reply
from sqlalchemy import select

from nonebot_plugin_strategy_router import BatchDecision, BatchExtension, Config, RouteContext, on_route
from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension
from nonebot_plugin_strategy_router.router.batch import window as batch
from nonebot_plugin_strategy_router.router.binding import bind, save_group
from nonebot_plugin_strategy_router.router.scope import Source
from nonebot_plugin_strategy_router.storage.models import History, Turn


class Classifier(BatchExtension):
    def __init__(self):
        self.calls = []
        self.decide = partition

    async def select(self, request):
        raise AssertionError("Unexpected single call")

    async def select_batch(self, request):
        self.calls.append(request)
        return self.decide(request)


def partition(request):
    groups = {}
    ignored = []
    for m in request.messages:
        if m.text == "chat":
            ignored.append(m.id)
            continue
        group = groups.setdefault(m.actor, dict(messages=[], anchor=m.id, key=m.options[0]))
        group["messages"].append(m.id)
        if m.text:
            group["anchor"] = m.id
    return BatchDecision(selections=list(groups.values()), ignored=ignored, deferred=[])


@pytest.fixture
async def setup(router, group, bot, monkeypatch):
    monkeypatch.setattr(batch, "IDLE", 0.14)
    monkeypatch.setattr(batch, "DEFER", 0.35)
    source = await Source.resolve("default", bot, group())
    seen = []

    async def only_text(event: Event):
        return bool(event.get_plaintext())

    route = on_route(
        "demo", "demo", rule=only_text, shareable=True, batch=True, accepts={"text", "file", "audio", "video", "image"}
    )

    @route.handle()
    async def handle(event: Event, ctx: RouteContext):
        seen.append((event, ctx))
        await route.finish("ok")

    extension = Classifier()
    router.extension = router.controller.routing.extension = extension
    await save_group(router, source, "desk", ["demo"])
    await bind(router, source, ["desk"], trigger="all", conversation="hybrid", batch="scene")

    async def send(event):
        return await router.dispatch(bot, event, automatic=True, send=True)

    yield source, seen, extension, send
    await router.aclose()


async def test_scene_native_anchor_and_dedup(setup, group, bot, router):
    _, seen, ext, send = setup
    events = [
        group([MessageSegment("file", {"name": "private.xlsx"})], directed=False),
        group("chat", user=105, directed=False),
        group("weather", user=104, directed=False),
        group("sales", directed=False),
    ]
    results = await asyncio.gather(*(send(e) for e in events))
    await asyncio.gather(*tuple(router._running_handlers))
    assert [r.accepted for r in results] == [True, False, True, True]
    assert len(ext.calls) == 1 and len(seen) == 2 and bot.send.await_count == 2
    assert "private.xlsx" not in ext.calls[0].model_dump_json()
    assert results[0].turn_id == results[3].turn_id and results[0].message is None
    event, ctx = next(pair for pair in seen if pair[0] is events[3])
    assert ctx.text == "sales" and ctx.attachments[0].segment is events[0].message[0]
    assert [m.event for m in ctx.messages] == [events[0], events[3]]
    assert (await send(events[0])).accepted and len(ext.calls) == 1
    async with router.store.tx() as db:
        assert len((await db.scalars(select(History).where(History.task_id == ctx.task_id))).all()) == 1
        assert sorted((await db.scalars(select(Turn.status))).all()) == [
            "dispatched",
            "dispatched",
            "ignored",
            "linked",
        ]


@pytest.mark.parametrize("kind,expected", [("record", "audio"), ("video", "video"), ("file", "file")])
async def test_media_waits_for_same_actor(setup, group, kind, expected, router):
    _, seen, ext, send = setup
    upload = group([MessageSegment(kind, {"file": "secret-id", "url": "https://example.org/hidden"})], directed=False)
    first = asyncio.create_task(send(upload))
    async with asyncio.timeout(3):
        while not any(i.deferred for i in router.windows.pending.values()):
            await asyncio.sleep(0.01)
    assert not ext.calls and not first.done()
    prompt = group("summarize", directed=False)
    assert (await send(prompt)).accepted and (await first).accepted
    assert len(ext.calls) == 1 and "secret-id" not in ext.calls[0].model_dump_json()
    assert seen[0][1].attachments[0].kind == expected and seen[0][0] is prompt


async def test_no_caption_no_inference(setup, group):
    _, seen, ext, send = setup
    assert not (await send(group([MessageSegment("file", {"name": "a"})], directed=False))).accepted
    assert not ext.calls and not seen


@pytest.mark.parametrize("fault", ["duplicate", "missing", "actor", "anchor", "key"])
async def test_invalid_partition_is_atomic(setup, group, fault):
    _, seen, ext, send = setup

    def invalid(req):
        result = partition(req)
        first, second = result.selections
        if fault == "duplicate":
            result.ignored.append(first.anchor)
        elif fault == "missing":
            result.selections.pop()
        elif fault == "actor":
            second.key = first.key
        elif fault == "anchor":
            second.anchor = first.anchor
        else:
            second.key = "unknown"
        return result

    ext.decide = invalid
    outcomes = await asyncio.gather(*(send(group("work", user=u, directed=False)) for u in (103, 104)))
    assert len(ext.calls) == 1 and not seen and not any(r.accepted for r in outcomes)


async def test_actor_isolation_and_opt_in(setup, group, router):
    source, seen, ext, send = setup
    with pytest.raises(ValueError):
        await bind(router, source, ["desk"], trigger="all", batch="scene")
    await bind(router, source, ["desk"], trigger="all", batch="actor")
    await asyncio.gather(*(send(group("work", user=u, directed=False)) for u in (103, 104)))
    assert len(ext.calls) == len(seen) == 2
    assert all(len(r.messages) == 1 for r in ext.calls)


async def test_cancel_inflight(setup, group, bot, router):
    _, seen, ext, send = setup
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def paused(req):
        entered.set()
        await resume.wait()
        return partition(req)

    ext.select_batch = paused
    future = asyncio.create_task(send(group("work", directed=False)))
    await asyncio.wait_for(entered.wait(), 2)
    assert (await router.dispatch(bot, group(), operation="cancel")).status == "cancelled"
    assert not (await future).accepted
    resume.set()
    assert not seen


async def test_batch_followup(setup, group):
    _, seen, ext, send = setup
    assert (await send(group("working", directed=False))).accepted
    assert (await send(group("details", directed=False))).accepted
    assert ext.calls[-1].candidates["c1"].action == "continue"
    assert seen[0][1].task_id == seen[1][1].task_id and len(seen[1][1].history) == 1


async def test_structured_batch_response(setup, group):
    _, _, ext, send = setup
    await send(group("work", directed=False))
    req = ext.calls[0]

    async def respond(request):
        body = json.loads(request.content)
        fmt = body["text"]["format"]
        assert fmt["strict"] and fmt["name"] == "batch_decision" and not body["store"]
        assert json.loads(body["input"]) == req.model_dump(mode="json")
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": partition(req).model_dump_json()}],
                    }
                ],
            },
        )

    model = OpenAIExtension(
        Config(strategy_router_model="model", strategy_router_key="test"), transport=httpx.MockTransport(respond)
    )
    try:
        assert await model.select_batch(req) == partition(req)
    finally:
        await model.on_shutdown()


async def test_propagation(setup, group, bot):
    from nonebot import on_message
    from nonebot.matcher import matchers
    from nonebot.message import handle_event

    _, seen, ext, _ = setup
    downstream = on_message(priority=95, block=False)
    received = []

    @downstream.handle()
    async def later(event: Event):
        received.append(event.get_plaintext())

    try:
        await asyncio.gather(*(handle_event(bot, group(t, directed=False)) for t in ("start", "chat", "detail")))
    finally:
        matchers[95].remove(downstream)
    assert received == ["chat"] and len(ext.calls) == 1 and len(seen) == 1
    assert seen[0][1].text == "start\ndetail"
    bot.send.assert_awaited_once()


async def test_batch_size_and_backpressure(setup, group, monkeypatch):
    _, seen, ext, send = setup
    monkeypatch.setattr(batch, "IDLE", 1.5)
    results = await asyncio.gather(*(send(group(str(i), directed=False)) for i in range(20)))
    assert len(ext.calls) == len(seen) == 1 and all(r.accepted for r in results)
    assert [m.text for m in seen[0][1].messages] == [str(i) for i in range(20)]


async def test_defer_only_once(setup, group, router):
    _, seen, ext, send = setup
    ext.decide = lambda req: BatchDecision(selections=[], deferred=[m.id for m in req.messages], ignored=[])
    one = asyncio.create_task(send(group("wait", directed=False)))
    async with asyncio.timeout(2):
        while not any(i.deferred for i in router.windows.pending.values()):
            await asyncio.sleep(0.01)
    two = asyncio.create_task(send(group("second", directed=False)))
    assert not any(r.accepted for r in await asyncio.gather(one, two))
    assert not seen and len(ext.calls) == 2


async def test_same_actor_independent_requests(setup, group, router):
    _, seen, ext, send = setup

    def separate(req):
        return BatchDecision(
            selections=[dict(messages=[m.id], anchor=m.id, key=m.options[0]) for m in reversed(req.messages)],
            ignored=[],
            deferred=[],
        )

    ext.decide = separate
    results = await asyncio.gather(*(send(group(t, directed=False)) for t in ("one", "two")))
    assert all(r.accepted for r in results) and len(seen) == 2
    assert seen[0][1].task_id != seen[1][1].task_id and not seen[1][1].history
    async with router.store.tx() as db:
        order = list(await db.scalars(select(Turn.id).order_by(Turn.seq)))
    assert [ctx.turn_id for _, ctx in seen] == order


async def test_restore_complete_text_group(setup, group, router, bot, monkeypatch):
    from nonebot_plugin_strategy_router.runtime.recovery import recover
    from nonebot_plugin_strategy_router.storage import event as codec

    _, seen, ext, send = setup
    router.config.strategy_router_persist_events = True
    saved = []
    original = router.run

    async def capture(*args, **kwargs):
        async with router.store.tx() as db:
            row = await db.get(Turn, kwargs["planned"].id)
            saved.append((row.id, row.payload))
        return batch.DispatchResult.ignored("interrupted")

    monkeypatch.setattr(router, "run", capture)
    await asyncio.gather(*(send(group(t, directed=False)) for t in ("first", "second")))
    monkeypatch.setattr(router, "run", original)
    key, payload = saved[0]
    assert payload and len(payload["events"]) == 2
    async with router.store.tx() as db:
        row = await db.get(Turn, key)
        row.status = "planned"
        row.payload = payload
        row.created -= 40
    monkeypatch.setattr(codec, "get_bots", lambda: {"42": bot})
    await recover(router)
    await recover(router)
    assert len(ext.calls) == len(seen) == 1 and seen[0][1].text == "first\nsecond"
    bot.send.assert_awaited_once()


async def test_rebind_discards_window(setup, group, router):
    source, seen, ext, send = setup
    waiting = asyncio.create_task(send(group("work", directed=False)))
    async with asyncio.timeout(2):
        while not router.windows.pending:
            await asyncio.sleep(0.01)
    await bind(router, source, [])
    assert not (await waiting).accepted and not ext.calls and not seen


async def test_image_labels_and_fault_isolation(setup, group, router, monkeypatch):
    from nonebot_plugin_strategy_router.router import selector

    _, seen, ext, send = setup
    ext.supports_images = True
    router.config.strategy_router_enable_images = True

    async def fetch(event, *args):
        if event.user_id == 104:
            raise ValueError
        return b"\x89PNG\r\n\x1a\nexample"

    monkeypatch.setattr(selector, "image_fetch", fetch)
    photo = MessageSegment("image", {"file": "sensitive", "url": "https://example.org/photo"})
    results = await asyncio.gather(
        *(send(group([photo, MessageSegment.text("look")], user=user, directed=False)) for user in (103, 104))
    )
    assert [r.accepted for r in results] == [True, False]
    assert len(seen) == len(ext.calls) == 1 and ext.calls[0].images[0][:2] == ("m1/a1", "image/png")
    assert "sensitive" not in ext.calls[0].model_dump_json()


async def test_admin_preview_and_unsupported_extension(setup, router, group, bot):
    from fakes import RulesExtension
    from nonebot.message import handle_event

    from nonebot_plugin_strategy_router import load_builtin_plugin

    source, _, _, _ = setup
    load_builtin_plugin("manage")

    async def command(text):
        bot.send.reset_mock()
        await handle_event(bot, group("/router " + text, user=101))
        assert bot.send.await_count == 1
        return str(bot.send.await_args.kwargs.get("message") or bot.send.await_args.args[1])

    preview = await command("bind desk --trigger all --batch actor")
    assert "batch=actor" in preview and "12s" in preview
    assert "saved" in await command("confirm " + preview.split("confirm ")[1].split()[0])
    assert "batch=actor" in await command("show")
    router.extension = RulesExtension()
    with pytest.raises(ValueError):
        await bind(router, source, ["desk"], trigger="all", batch="actor")


async def test_actor_only_never_merges_without_route_opt_in(setup, router, group):
    source, seen, ext, send = setup
    plain = on_route("plain", "plain")

    @plain.handle()
    async def handle():
        seen.append("unexpected")

    await save_group(router, source, "solo", ["plain"])
    await bind(router, source, ["solo"], trigger="all", batch="actor")
    results = await asyncio.gather(*(send(group(t, directed=False)) for t in ("work", "details")))
    assert len(ext.calls) == 1 and not seen and not any(r.accepted for r in results)


async def test_duplicate_waiter_and_shutdown(setup, router, group):
    _, seen, ext, send = setup
    event = group("work", directed=False)
    results = await asyncio.gather(send(event), send(event))
    assert all(r.accepted for r in results) and len(seen) == len(ext.calls) == 1
    waiter = asyncio.create_task(send(group("later", directed=False)))
    async with asyncio.timeout(3):
        while not router.windows.pending:
            await asyncio.sleep(0.01)
    await router.aclose()
    assert not (await waiter).accepted and not router.windows.timers and not router.windows.pending


async def test_unstable_extension_and_no_retry(setup, group):
    _, seen, ext, send = setup

    def offline(req):
        raise TimeoutError

    ext.decide = offline
    results = await asyncio.gather(*(send(group(t, directed=False)) for t in ("work", "details")))
    assert len(ext.calls) == 1 and not seen and not any(r.accepted for r in results)


def test_batch_requires_native_context(router):
    route = on_route("demo", "demo", batch=True)

    @route.handle()
    async def handle(event: Event):
        return event.get_plaintext()

    with pytest.raises(ValueError, match="RouteContext"):
        router.registry.freeze()
    with pytest.raises(ValueError, match="routable messages"):
        on_route("notice", "notice", batch=True, event_types={"notice"})


async def test_same_bucket_requires_one_owner(setup, router, bot, group):
    from nonebot_plugin_strategy_router.router import Router

    _, seen, ext, send = setup
    other = Router(router.registry, Classifier(), router.store)
    first = asyncio.create_task(send(group("first", directed=False)))
    async with asyncio.timeout(3):
        while not router.windows.pending:
            await asyncio.sleep(0.01)
    try:
        result = await other.dispatch(bot, group("second", directed=False), automatic=True, send=True)
        assert result.status == "batch_owner" and not result.accepted
        assert (await first).accepted and len(ext.calls) == len(seen) == 1
    finally:
        await other.aclose()


async def wait_for_count(router, n):
    async with asyncio.timeout(4):
        while len(router.windows.pending) < n:
            await asyncio.sleep(0.005)


async def test_three_actors(setup, router, group, monkeypatch):
    source, seen, ext, send = setup
    await bind(router, source, ["desk"], trigger="all", batch="actor")
    monkeypatch.setattr(batch, "IDLE", 1.0)
    tasks = [asyncio.create_task(send(group("work", user=u, directed=False))) for u in (103, 104, 105)]
    await wait_for_count(router, 3)
    results = await asyncio.gather(*tasks)
    assert all(r.accepted for r in results), [(r.status, r.reason) for r in results]


async def test_shared_other_explicit(setup, router, group, bot, monkeypatch):
    source, seen, ext, send = setup
    await bind(router, source, ["desk"], trigger="all", conversation="shared", batch="scene")
    monkeypatch.setattr(batch, "IDLE", 0.6)
    first = asyncio.create_task(send(group("work", user=103, directed=False)))
    await wait_for_count(router, 1)
    result = await router.dispatch(bot, group("", user=104), route_id="demo", send=True)
    original = await first
    assert original.accepted, (result.status, original.reason, len(seen))


async def test_deferred_race(setup, router, group):
    source, seen, ext, send = setup
    started = asyncio.Event()
    resume = asyncio.Event()
    calls = []

    async def classify(req):
        calls.append([m.text for m in req.messages])
        if len(calls) == 1:
            started.set()
            await resume.wait()
            return BatchDecision(selections=[], ignored=[], deferred=["m1"])
        return partition(req)

    ext.select_batch = classify
    first = asyncio.create_task(send(group("start", directed=False)))
    await asyncio.wait_for(started.wait(), 3)
    second = asyncio.create_task(send(group("detail", directed=False)))
    await wait_for_count(router, 2)
    await asyncio.sleep(0.24)
    assert calls == [["start"]]
    resume.set()
    r = await asyncio.gather(first, second)
    assert all(i.accepted for i in r) and len(seen) == 1 and seen[0][1].text == "start\ndetail", (
        calls,
        [i.reason for i in r],
        [ctx.text for _, ctx in seen],
    )


async def test_followup_context(setup, router, group):
    source, seen, ext, send = setup
    await bind(router, source, ["desk"], trigger="all", batch="actor")
    router.config.strategy_router_history_turns = 2
    await send(group("weather in Hangzhou", directed=False))
    await send(group("tomorrow?", directed=False))
    req = ext.calls[-1]
    assert "Hangzhou" in req.model_dump_json(), req.model_dump_json()


async def test_quoted_media(setup, group, router, bot):
    _, seen, ext, send = setup
    router.config.strategy_router_persist_events = True
    msg = group("summarize", directed=False)
    msg.reply = Reply(
        time=123,
        message_type="group",
        message_id=999,
        real_id=1,
        sender={"user_id": 789},
        message=Message([MessageSegment("file", {"name": "synthetic-attachment.csv"})]),
    )
    gate = asyncio.Event()
    go = asyncio.Event()
    run = router.run

    async def pause(*args, **kwargs):
        gate.set()
        await go.wait()
        return await run(*args, **kwargs)

    router.run = pause
    task = asyncio.create_task(send(msg))
    await asyncio.wait_for(gate.wait(), 4)
    async with router.store.tx() as db:
        snapshot = await db.scalar(select(Turn.payload))
    go.set()
    await task
    await asyncio.gather(*tuple(router._running_handlers))
    assert snapshot is None and bot.send.await_count == 1


async def test_reply_mapping(setup, group):
    _, _, ext, send = setup
    first = group("first", directed=False, mid=999)
    msg = group("explain this", directed=False)
    msg.reply = Reply(
        time=123, message_type="group", message_id=999, real_id=1, sender={"user_id": 103}, message=first.message
    )
    await asyncio.gather(send(first), send(msg))
    assert ext.calls[0].messages[1].reply_to == "m1"


async def test_shared_cancel_is_scoped(setup, router, group, bot, monkeypatch):
    source, seen, ext, send = setup
    await bind(router, source, ["desk"], trigger="all", conversation="shared", batch="scene")
    monkeypatch.setattr(batch, "IDLE", 0.6)
    first = asyncio.create_task(send(group("first", directed=False)))
    await wait_for_count(router, 1)
    other = asyncio.create_task(send(group("other", user=104, directed=False)))
    await wait_for_count(router, 2)
    assert (await router.dispatch(bot, group(), operation="cancel")).status == "cancelled"
    assert not (await first).accepted and (await other).accepted
    assert [ctx.text for _, ctx in seen] == ["other"]


@pytest.mark.parametrize("reference", ["member", "stranger"])
async def test_private_reply_projection(setup, router, group, bot, reference):
    _, _, ext, send = setup
    router.config.strategy_router_history_turns = 2
    first = group("Hangzhou", directed=False, mid=998)
    last = group("weather", directed=False, mid=999)
    assert all(r.accepted for r in await asyncio.gather(send(first), send(last)))
    msg = group("tomorrow?", directed=False, user=104 if reference == "stranger" else 103)
    msg.reply = Reply(
        time=123,
        message_type="group",
        message_id=999,
        real_id=1,
        sender={"user_id": 103},
        message=last.message,
    )
    await send(msg)
    req = ext.calls[-1]
    assert "Hangzhou" not in req.model_dump_json()
    assert req.messages[0].reply_to_candidate == (None if reference == "stranger" else "c1")


@pytest.mark.parametrize("split", [False, True])
async def test_album_evidence_and_atomicity(setup, router, group, monkeypatch, split):
    from nonebot_plugin_strategy_router.router import selector

    _, seen, ext, send = setup
    ext.supports_images = True
    router.config.strategy_router_enable_images = True

    async def fetch(*args):
        return b"\x89PNG\r\n\x1a\nexample"

    monkeypatch.setattr(selector, "image_fetch", fetch)
    events = [
        group([MessageSegment("image", {"file": "private"}), MessageSegment.text("look")], directed=False).model_copy(
            update={"media_group_id": "raw-album"}
        )
        for _ in range(6)
    ]
    if split:
        ext.decide = lambda req: BatchDecision(
            selections=[dict(messages=[m.id], anchor=m.id, key=m.options[0]) for m in req.messages],
            ignored=[],
            deferred=[],
        )
    results = await asyncio.gather(*(send(e) for e in events))
    assert len(ext.calls) == 1 and len(ext.calls[0].images) == 4
    assert {m.media_group for m in ext.calls[0].messages} == {"p1"}
    assert "raw-album" not in ext.calls[0].model_dump_json()
    if split:
        assert not seen and not any(r.accepted for r in results)
    else:
        assert all(r.accepted for r in results) and len(seen) == 1 and len(seen[0][1].attachments) == 6


async def test_recall_notice(setup, router, group, bot, monkeypatch):
    from nonebot.adapters.onebot.v11.event import GroupRecallNoticeEvent
    from nonebot.message import handle_event

    _, seen, ext, send = setup
    monkeypatch.setattr(batch, "IDLE", 0.7)
    original = group("old", directed=False)
    work = asyncio.create_task(send(original))
    await wait_for_count(router, 1)
    notice = GroupRecallNoticeEvent(
        time=123,
        self_id=42,
        post_type="notice",
        notice_type="group_recall",
        group_id=11,
        user_id=103,
        operator_id=101,
        message_id=original.message_id,
    )
    await handle_event(bot, notice)
    assert not (await work).accepted and not seen and not ext.calls


async def test_withdraw_during_decision(setup, router, group, bot):
    from nonebot_plugin_strategy_router import invalidate_message

    _, seen, ext, send = setup
    gate = asyncio.Event()
    go = asyncio.Event()

    async def pause(req):
        gate.set()
        await go.wait()
        return partition(req)

    ext.select_batch = pause
    original = group("old", directed=False)
    tasks = [asyncio.create_task(send(e)) for e in (original, group("unrelated", user=104, directed=False))]
    await asyncio.wait_for(gate.wait(), 4)
    try:
        assert not await invalidate_message(bot, group(user=104, mid=original.message_id))
        assert await invalidate_message(bot, original)
    finally:
        go.set()
    results = await asyncio.gather(*tasks)
    assert [r.accepted for r in results] == [False, True]
    assert [ctx.text for _, ctx in seen] == ["unrelated"]


async def test_followup_waits_for_commit(setup, router, group, monkeypatch):
    _, seen, ext, send = setup
    gate, release = asyncio.Event(), asyncio.Event()
    commit = router.store.commit

    async def hold(*args, **kwargs):
        gate.set()
        await release.wait()
        await commit(*args, **kwargs)

    monkeypatch.setattr(router.store, "commit", hold)
    first = asyncio.create_task(send(group("working", directed=False)))
    await asyncio.wait_for(gate.wait(), 4)
    second = asyncio.create_task(send(group("detail", directed=False)))
    try:
        await wait_for_count(router, 2)
        await asyncio.sleep(0.25)
        assert len(ext.calls) == 1
    finally:
        release.set()
    assert all(r.accepted for r in await asyncio.gather(first, second))
    assert seen[0][1].task_id == seen[1][1].task_id
    assert ext.calls[-1].candidates["c1"].action == "continue"


async def test_actor_queue_pressure(setup, router, group, monkeypatch):
    source, seen, ext, send = setup
    await bind(router, source, ["desk"], trigger="all", batch="actor")
    monkeypatch.setattr(batch, "IDLE", 0.3)
    active = peak = 0
    starts = []

    async def delayed(req):
        nonlocal active, peak
        starts.append(asyncio.get_running_loop().time())
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.24)
        active -= 1
        return partition(req)

    ext.select_batch = delayed
    results = await asyncio.gather(*(send(group("work", user=u, directed=False)) for u in range(201, 213)))
    assert all(r.accepted for r in results) and len(seen) == 12
    assert peak <= 2 and starts[-1] - starts[0] >= 1.2
    assert not router.windows.pending and not router.windows.tails


async def test_oversize_album_is_not_split(setup, group, monkeypatch):
    _, seen, ext, send = setup
    monkeypatch.setattr(batch, "IDLE", 1.5)
    items = [group("frame", directed=False).model_copy(update={"media_group_id": "shared"}) for _ in range(21)]
    results = await asyncio.gather(*(send(i) for i in items))
    assert not any(r.accepted for r in results) and not ext.calls and not seen
