import asyncio

from fakes import RulesProvider

from nonebot_plugin_strategy_router import RouteDecision, RouteResult


async def test_cancel_and_late_result(make, event, bot):
    started, release = asyncio.Event(), asyncio.Event()

    class Slow(RulesProvider):
        async def decide(self, *, state, options):
            if state.text == "old":
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
            return RouteDecision.matched("c1")

    seen = []

    async def handle(message):
        seen.append(str(message))
        return "ok"

    r = make(("sales", handle), provider=Slow())
    old = asyncio.create_task(r.dispatch(bot, event("old"), send=True))
    await asyncio.wait_for(started.wait(), 3)
    queued = asyncio.Event()
    second = asyncio.create_task(r.dispatch(bot, event("followup"), accepted=queued.set))
    await asyncio.wait_for(queued.wait(), 2)
    cancel = event("/route cancel")
    assert (await r.dispatch(bot, cancel, command=True)).status == "cancelled"
    assert (await r.dispatch(bot, event("new"))).status == "done"
    assert (await r.dispatch(bot, cancel, command=True)).status == "duplicate"
    release.set()
    assert (await old).status == (await second).status == "cancelled"
    assert seen == ["new"] and bot.send.await_count == 0


async def test_cancel_handler(make, event, bot):
    started = asyncio.Event()

    async def handler(message, *, ctx):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            assert ctx.cancelled.is_set()
        return RouteResult("late", "working")

    r = make(({"route_id": "slow", "affinity": "sticky"}, handler))
    pending = asyncio.create_task(r.dispatch(bot, event(), send=True))
    await asyncio.wait_for(started.wait(), 3)
    await r.dispatch(bot, event("/route cancel"), command=True)
    assert (await pending).status == "cancelled"
    assert not bot.send.await_count
