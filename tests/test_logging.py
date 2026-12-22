import asyncio
from collections import defaultdict
from unittest.mock import AsyncMock

import pytest
from nonebot import logger
from nonebot.adapters import Event
from nonebot.message import handle_event

from nonebot_plugin_strategy_router import on_route
from nonebot_plugin_strategy_router.router.binding import bind, save_group
from nonebot_plugin_strategy_router.router.scope import Source
from nonebot_plugin_strategy_router.runtime.log import trace_id


@pytest.fixture
def records():
    rows = []
    sink = logger.add(
        lambda m: rows.append(m.record["extra"]),
        level="DEBUG",
        filter=lambda r: r["extra"].get("component") == "strategy-router",
    )
    try:
        yield rows
    finally:
        logger.remove(sink)


async def test_pipeline_metadata(router, bot, event, records):
    router.extension.model = "local-test"
    demo = on_route("demo", "private-description")

    @demo.handle()
    async def handle():
        await demo.finish("private-answer")

    result = await router.dispatch(bot, event("private-body", user=987654321), event_id="private-id", send=True)
    assert result.status == "dispatched"
    await asyncio.gather(*tuple(router._running_handlers))
    phases = [
        "received",
        "binding",
        "admission",
        "permission",
        "candidates",
        "decision",
        "turn",
    ]
    assert [r["phase"] for r in records if r["phase"] in phases] == phases
    by_phase = {r["phase"]: r for r in records}
    assert by_phase["handler"]["action"] == "new"
    assert by_phase["handler"]["task_id"] == by_phase["turn"]["task_id"] == result.task_id
    assert by_phase["handler"]["turn_id"] == result.turn_id
    assert by_phase["input"]["has_text"]
    assert by_phase["queue"]["wait_ms"] >= 0
    assert by_phase["storage"]["result"] == "committed"
    assert len({r["trace_id"] for r in records}) == 1 and records[0]["trace_id"]
    assert records[0]["adapter"] == "OneBot V11" and records[0]["session_type"] == "private"
    assert records[0]["event_type"] == "message"
    assert records[1]["groups"] == ["suite"] and records[1]["mode"] == "auto" and records[1]["trigger"] == "mention"
    assert by_phase["permission"]["result"] == "allowed" and by_phase["candidates"]["routes"] == ["demo"]
    assert by_phase["decision"]["model"] == "local-test" and by_phase["decision"]["route"] == "demo"
    assert all(by_phase[i]["duration_ms"] >= 0 for i in ("decision", "handler", "turn"))
    assert by_phase["turn"]["turn_id"] == result.turn_id
    assert "private-" not in str(records) and "987654321" not in str(records)
    assert trace_id.get() is None


async def test_concurrent_dispatch_and_early_returns(router, bot, event, records):
    barrier = asyncio.Barrier(2)
    demo = on_route("demo", "demo")

    @demo.handle()
    async def handle(event: Event):
        await barrier.wait()
        if event.get_plaintext() == "fail":
            raise RuntimeError("never-log-this")

    async with asyncio.timeout(5):
        await asyncio.gather(router.dispatch(bot, event("ok")), router.dispatch(bot, event("fail", user=102)))
        await asyncio.gather(*tuple(router._running_handlers))
    await router.dispatch(bot, event(" "))
    await router.dispatch(bot, event(user=42))
    traces = defaultdict(list)
    for record in records:
        traces[record["trace_id"]].append(record)
    assert len(traces) == 4 and "never-log-this" not in str(records)
    for rows in traces.values():
        assert rows[0]["phase"] == "received"
        assert sum(r["phase"] == "turn" for r in rows) == 1
    assert any(r["phase"] == "handler" and r["result"] == "failed" for r in records)


async def test_direct_route_decision_log(router, bot, event, records):
    route = on_route("demo", "demo")

    @route.handle()
    async def handle():
        await route.finish("ok")

    src = await Source.resolve("default", bot, event())
    await save_group(router, src, "desk", ["demo"], mode="direct")
    await bind(router, src, ["desk"])
    result = await router.dispatch(bot, event(), send=True)
    await asyncio.gather(*tuple(router._running_handlers))
    (decision,) = [r for r in records if r["phase"] == "decision"]
    assert result.status == "dispatched"
    assert decision["source"] == "direct" and decision["model"] is None and not router.extension.calls


async def test_denied_route_not_in_candidates(router, bot, event, records):
    async def deny():
        return False

    on_route("demo", "demo", permission=deny)
    await router.dispatch(bot, event())
    assert any(r["phase"] == "permission" and r["result"] == "denied" for r in records)
    assert [r["routes"] for r in records if r["phase"] == "candidates"] == [[]]
    assert records[-1]["result"] == "no_match"
    assert any(r["phase"] == "eligibility" and r["denied"] == 1 for r in records)


async def test_command_bypass(router, bot, event, records):
    await handle_event(bot, event("/not-a-router-command private-payload"))
    assert [r["phase"] for r in records] == ["received", "admission"]
    assert records[1]["reason"] == "command" and records[0]["trace_id"] == records[1]["trace_id"]
    assert "private-payload" not in str(records) and not router.extension.calls


async def test_handler_cancelled_on_aclose_log(router, bot, event, records):
    started = asyncio.Event()
    demo = on_route("demo", "demo")

    @demo.handle()
    async def handle():
        started.set()
        await asyncio.Event().wait()

    result = await router.dispatch(bot, event())
    assert result.status == "dispatched"
    await asyncio.wait_for(started.wait(), timeout=2)
    await router.aclose()
    assert any(r["phase"] == "handler" and r["result"] == "cancelled" for r in records)


async def test_request_retry_metadata(records):
    from nonebot_plugin_strategy_router.builtins.extensions import RequestBudget
    from nonebot_plugin_strategy_router.errors import ExtensionError

    call = AsyncMock(
        side_effect=[ExtensionError("private-detail", status_code=429, retryable=True, retry_after=0), "ok"]
    )
    assert await RequestBudget().run(call, stage="intent") == "ok"
    assert [(r["result"], r["attempt"]) for r in records] == [("retry", 1), ("completed", 2)]
    assert records[0]["status_code"] == 429 and records[0]["delay_ms"] == 0
    assert "private-detail" not in str(records)
