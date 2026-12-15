"""Exercise the real queue, permissions, SQL transactions and native matchers."""

import asyncio

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from uniperm import grant_subject, revoke_subject

from nonebot_plugin_strategy_router import Provider, RouteDecision, RouteResult
from nonebot_plugin_strategy_router.storage.models import Task


class Script(Provider):
    def __init__(self, *steps):
        self.steps = iter(steps)
        self.calls = []

    async def decide(self, *, state, options):
        self.calls.append((state, options))
        step = next(self.steps)
        if isinstance(step, RouteDecision):
            return step
        for key, option in options.items():
            if (option.description, option.action) == step:
                return RouteDecision.matched(key)
        raise AssertionError(f"Missing candidate: {step}")


async def work(message):
    return RouteResult("in progress", "working", summary="private notes", resume_ref="local-ref")


async def done(message):
    return "done"


async def test_interrupt_follow_up_and_resume_after_restart(make, event, bot):
    seen = []

    async def report(message, *, ctx):
        seen.append((message, ctx))
        if not ctx.attachments:
            return RouteResult(
                "Upload",
                "need_input",
                missing=("file",),
                summary="Q4 report",
                resume_ref="private-key",
                question="Which workbook?",
            )
        return "processed"

    routes = (({"route_id": "report", "accepts": ["text", "file"]}, report), ("weather", done))
    script = Script(("report", "new"), ("weather", "new"), ("weather", "continue"), ("report", "resume"))
    router = make(*routes, provider=script, strategy_router_history_turns=3)
    first = await router.dispatch(bot, event("analyze Q4"))
    weather = await router.dispatch(bot, event("forecast for London"))
    assert weather.status == "done" and first.status == "need_input"
    assert script.calls[1][0].expected == ("file",)
    assert script.calls[1][0].status == "waiting_input"
    await router.aclose()
    router = make(*routes, provider=script, strategy_router_history_turns=3)
    assert (await router.dispatch(bot, event("tomorrow?"))).task_id == weather.task_id
    state, options = script.calls[2]
    assert [t.text for t in state.history] == ["forecast for London"]
    (paused,) = (o for o in options.values() if o.action == "resume")
    assert paused.summary == "Q4 report" and paused.question == "Which workbook?"
    assert paused.waiting_input and paused.expected == ("file",)
    upload = event(Message([MessageSegment.text("the report"), MessageSegment("file", {"name": "private-file"})]))
    final = await router.dispatch(bot, upload)
    assert final.task_id == first.task_id and final.status == "done"
    assert len(seen) == 2 and seen[-1][0] is upload.message
    ctx = seen[-1][1]
    assert ctx.resume_ref == "private-key" and ctx.missing == ("file",)
    assert [h["text"] for h in ctx.history] == ["analyze Q4"]
    assert len(script.calls) == 4 and all(
        v not in str(script.calls) for v in (first.task_id, "private-key", "private-file")
    )


async def test_file_without_caption_can_resume_unique_waiter(make, event, bot):
    async def upload(message, *, ctx):
        return "ok" if ctx.attachments else RouteResult("file?", "need_input", missing=("file",))

    script = Script(("upload", "new"), ("weather", "new"))
    r = make(
        ({"route_id": "upload", "accepts": ["text", "file"]}, upload),
        ("weather", done),
        provider=script,
    )
    old = await r.dispatch(bot, event("upload"))
    await r.dispatch(bot, event("weather"))
    file = event(Message([MessageSegment("file", {})]))
    result = await r.dispatch(bot, file)
    assert result.task_id == old.task_id and result.status == "done" and len(script.calls) == 2


async def test_same_skill_new_task_and_failed_switch_preserve_ownership(make, bot, event):
    seen = []

    async def handle(message, *, ctx):
        seen.append(ctx.history)
        return RouteResult("ok", "working", summary=ctx.text)

    async def failed(message):
        return RouteResult("unavailable", "failed")

    script = Script(("kb", "new"), ("bad", "new"), RouteDecision.no_match(), ("kb", "new"), ("kb", "resume"))
    r = make(("kb", handle), ("bad", failed), provider=script)
    a = await r.dispatch(bot, event("alpha"))
    assert (await r.dispatch(bot, event("bad"))).status == "failed"
    assert (await r.dispatch(bot, event("unknown"))).status == "no_match"
    async with r.store.tx() as db:
        assert (await db.get(Task, a.task_id)).status == "active"
    b = await r.dispatch(bot, event("beta"))
    assert a.task_id != b.task_id and seen == [(), ()]
    assert (await r.dispatch(bot, event("return to alpha"))).task_id == a.task_id
    assert [h["text"] for h in seen[-1]] == ["alpha"]
    async with r.store.tx() as db:
        assert (await db.get(Task, b.task_id)).status == "suspended"


@pytest.mark.parametrize("barrier", ["new", "cancel", "expiry", "provider", "revision", "scope", "local", "none"])
async def test_auto_resume_barriers(make, bot, event, barrier):
    now = [5000.0]
    spec = {"route_id": "work"}

    def start(**config):
        return make((spec, work), ("weather", done), clock=lambda: now[0], **config)

    r = start()
    a = await r.dispatch(bot, event("work"), route_id="work")
    await r.dispatch(bot, event("weather"), route_id="weather")
    if barrier in ("new", "cancel"):
        await r.dispatch(bot, event("/route " + barrier), command=True)
    elif barrier == "expiry":
        now[0] += 1800
    elif barrier == "provider":
        r = start(strategy_router_model="another")
    elif barrier == "revision":
        spec["revision"] = "2"
        r = start()
    elif barrier in ("local", "none"):
        spec["context_scope"] = barrier
        r = start()
    await r.dispatch(bot, event("weather", user=102 if barrier == "scope" else 101))
    assert not any(o.action == "resume" for o in r.provider.calls[-1][1].values())
    assert "private notes" not in str(r.provider.calls) and a.task_id not in str(r.provider.calls)


async def test_revoked_suspended_route_is_not_in_model_input(make, event, bot):
    await grant_subject("default", "router.use")
    await grant_subject("default", "sales.read")
    r = make(({"route_id": "sales", "permission_node": "sales.read"}, work), ("weather", done))
    assert (await r.dispatch(bot, event("sales", user=103))).status == "working"
    assert (await r.dispatch(bot, event("weather", user=103))).status == "done"
    await revoke_subject("default", "sales.read")
    await r.dispatch(bot, event("again", user=103))
    assert all(o.description != "sales" for o in r.provider.calls[-1][1].values())
    assert "private notes" not in str(r.provider.calls[-1])


@pytest.mark.parametrize("expired", [False, True])
async def test_confirm_resume_revalidates_original_task(make, event, bot, expired):
    now = [5000.0]
    script = Script(("work", "resume"))
    seen = []

    async def handler(message):
        seen.append(message)
        return RouteResult("ok", "working")

    r = make(
        ("work", handler),
        ("other", work),
        provider=script,
        clock=lambda: now[0],
        strategy_router_confirm_switch=True,
    )
    first = await r.dispatch(bot, event("start"), route_id="work")
    now[0] += 1700
    await r.dispatch(bot, event("other"), route_id="other")
    original = event("back to work")
    assert (await r.dispatch(bot, original)).status == "confirm"
    if expired:
        now[0] += 101
    result = await r.dispatch(bot, event("yes"))
    assert len(script.calls) == 1
    if expired:
        assert result.status == "expired" and len(seen) == 1
    else:
        assert result.task_id == first.task_id and seen[-1] is original.message


async def test_identical_resume_options_cannot_be_guessed(make, bot, event):
    script = Script(("work", "new"), ("work", "new"), ("weather", "new"), ("work", "resume"))
    r = make(("work", work), ("weather", done), provider=script)
    for text in ("first", "second", "weather"):
        await r.dispatch(bot, event(text))
    assert (await r.dispatch(bot, event("resume"))).status == "ambiguous"
    assert r.metrics.counts["handler", "working"] == 2


async def test_cancel_during_resume_classification(make, bot, event):
    started = asyncio.Event()

    class Slow(Provider):
        async def decide(self, *, state, options):
            key = next(k for k, o in options.items() if o.action == "resume")
            started.set()
            await asyncio.Event().wait()
            return RouteDecision.matched(key)

    r = make(("work", work), ("weather", done), provider=Slow())
    first = await r.dispatch(bot, event("work"), route_id="work")
    await r.dispatch(bot, event("weather"), route_id="weather")
    turn = asyncio.create_task(r.dispatch(bot, event("back")))
    await asyncio.wait_for(started.wait(), 4)
    assert (await r.dispatch(bot, event("/route cancel"), command=True)).status == "cancelled"
    assert (await turn).status == "cancelled"
    async with r.store.tx() as db:
        assert (await db.get(Task, first.task_id)).status == "suspended"


async def test_history_opt_in_is_bounded_and_never_retroactive(make, bot, event):
    async def answer(message, *, ctx):
        assert all("share_with" not in row for row in ctx.history)
        return "r" * 800

    r = make(("skill", answer))
    a = await r.dispatch(bot, event("local private input"))
    await r.aclose()
    r = make(("skill", answer), strategy_router_history_turns=3)
    for i in range(5):
        assert (await r.dispatch(bot, event(str(i) + "x" * 600))).task_id == a.task_id
    assert not r.provider.calls[0][0].history
    turns = r.provider.calls[-1][0].history
    assert [t.text[0] for t in turns] == ["1", "2", "3"]
    assert all(len(t.text) == len(t.reply) == 384 for t in turns)
    assert "local private input" not in str(r.provider.calls)
    await r.aclose()
    for config in ({}, {"strategy_router_history_turns": 3, "strategy_router_model": "other"}):
        r = make(("skill", answer), **config)
        await r.dispatch(bot, event("again"))
        assert not r.provider.calls[0][0].history
        await r.aclose()


async def test_context_none_hides_summary_and_history(make, bot, event):
    async def restricted(message, *, ctx):
        assert not ctx.history
        return RouteResult("private reply", "working", summary="private summary", question="secret")

    r = make(
        ({"route_id": "restricted", "context_scope": "none"}, restricted),
        strategy_router_history_turns=3,
    )
    first = await r.dispatch(bot, event("start"))
    second = await r.dispatch(bot, event("more"))
    assert first.task_id == second.task_id
    state = r.provider.calls[-1][0]
    assert not state.history and not state.summary and not state.question


async def test_three_way_ambiguity_selects_original_event(make, bot, event):
    seen = []

    async def answer(message):
        seen.append(message)
        return "ok"

    script = Script(("a", "new"), RouteDecision.ambiguous())
    r = make(("a", answer), ("b", answer), provider=script)
    first = await r.dispatch(bot, event("start"))
    original = event("which?")
    assert (await r.dispatch(bot, original)).status == "ambiguous"
    result = await r.dispatch(bot, event("3"))
    assert result.route_id == "b" and result.task_id != first.task_id
    assert len(script.calls) == 2 and seen[-1] is original.message


async def test_resume_before_attachment_rebinds_without_running_handler(make, bot, event):
    seen = []

    async def upload(message, *, ctx):
        seen.append(ctx)
        return "processed" if ctx.attachments else RouteResult("file?", "need_input", missing=("file",))

    script = Script(("upload", "new"), ("weather", "new"), ("upload", "resume"))
    r = make(
        ({"route_id": "upload", "accepts": ["text", "file"]}, upload),
        ("weather", done),
        provider=script,
    )
    a = await r.dispatch(bot, event("upload"))
    await r.dispatch(bot, event("weather"))
    again = await r.dispatch(bot, event("here is the report"))
    assert again.status == "need_input" and again.task_id == a.task_id and len(seen) == 1
    result = await r.dispatch(bot, event(Message([MessageSegment("file", {})])))
    assert result.task_id == a.task_id and len(seen) == 2 and len(script.calls) == 3


async def test_sticky_text_question_remains_local(make, bot, event):
    async def form(message, *, ctx):
        return "ok" if ctx.missing else RouteResult("city?", "need_input", missing=("city",))

    r = make(({"route_id": "form", "affinity": "sticky"}, form), ("other", done))
    a = await r.dispatch(bot, event("form"))
    b = await r.dispatch(bot, event("other"))
    assert b.task_id == a.task_id and len(r.provider.calls) == 1
