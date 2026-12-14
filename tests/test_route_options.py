from typing import Annotated
from unittest.mock import AsyncMock

import pytest
from fakes import RulesProvider
from nonebot import logger
from nonebot.adapters import Event, Message
from nonebot.matcher import matchers
from nonebot.message import handle_event
from nonebot.params import Command, CommandArg, Depends, EventMessage
from nonebot.rule import TrieRule
from nonebot.typing import T_State
from uniperm import PermCtx

from nonebot_plugin_strategy_router import Config, lifecycle, matcher, on_route
from nonebot_plugin_strategy_router.matcher import RouteRegistry
from nonebot_plugin_strategy_router.router import Router
from nonebot_plugin_strategy_router.storage import TaskStore


@pytest.fixture
def router(monkeypatch):
    registry = RouteRegistry()
    monkeypatch.setattr(matcher, "registry", registry)
    config = Config(strategy_router_enabled=True, strategy_router_provider="fakes")
    instance = Router(config, registry, RulesProvider(), TaskStore(config))
    monkeypatch.setattr(lifecycle, "runtime", instance)
    return instance


async def test_native_rule_state_permission_and_payload(router, bot, event):
    calls = []
    tag = object()

    async def resource(event: Event):
        calls.append("open")
        yield event.get_message()
        calls.append("close")

    async def allow(event: Event):
        return event.get_plaintext() != "denied"

    async def rule(state: T_State, msg: Annotated[Message, Depends(resource)]):
        calls.append("rule")
        state["matched"] = msg
        return str(msg).strip() != "skip"

    async def first(state: T_State):
        calls.append(state["default"])

    item = on_route(
        "native",
        "native",
        permission_node="router.use",
        handlers=[first],
        state={"default": "first"},
        rule=rule,
        permission=allow,
    )

    @item.handle()
    async def run(
        event: Event,
        state: T_State,
        user: PermCtx,
        payload: Annotated[Message, EventMessage()],
        cached: Annotated[Message, Depends(resource)],
    ):
        calls.append("handler")
        assert state["tag"] is tag
        assert event is original and state["matched"] is payload is cached is original.message
        assert user.user_id == "101" and user.scene_type == "private"
        await item.finish(payload)

    router.registry.freeze()
    assert (await router.dispatch(bot, event("denied"))).status == "no_match"
    assert (await router.dispatch(bot, event("denied"), route_id="native")).status == "denied"
    assert not calls
    assert (await router.dispatch(bot, event("skip"))).status == "no_match"
    assert calls == ["open", "rule", "close"]
    assert not router.provider.calls
    calls.clear()
    original = event("  native\n ")
    initial = {"tag": tag}
    from nonebot_plugin_strategy_router import dispatch

    result = await dispatch(bot, original, state=initial)
    assert result.message is original.message and result.status == "done"
    assert initial == {"tag": tag}
    assert calls == ["open", "rule", "first", "handler", "close"]
    assert len(router.provider.calls) == 1
    assert item.module_name == __name__


async def test_command_bridge(router, bot, event, monkeypatch):
    seen = []
    monkeypatch.setattr(TrieRule, "prefix", type(TrieRule.prefix)())
    previous = set(matchers[27])
    direct = on_route(
        "inventory",
        "inventory",
        permission_node="router.use",
        cmd=("stock", "read"),
        aliases={"lookup"},
        force_whitespace=True,
        state={"label": "ok"},
        priority=27,
        block=True,
    )
    (command,) = set(matchers[27]) - previous

    @direct.handle()
    async def handle(
        event: Event,
        state: T_State,
        cmd: Annotated[tuple[str, ...], Command()],
        arg: Annotated[Message, CommandArg()],
        msg: Annotated[Message, EventMessage()],
    ):
        seen.append((event, cmd, str(arg), msg))
        await direct.finish(state["label"])

    router.registry.freeze()
    monkeypatch.setattr(router.scheduler, "run", AsyncMock())
    try:
        assert command.block and command.module_name == __name__
        original = event("/stock.read red")
        await handle_event(bot, original)
        await handle_event(bot, event("/lookup blue"))
        await handle_event(bot, event("/lookupbad"))
        await handle_event(bot, event("/lookup blocked", user=999))
        assert len(seen) == 2
        assert seen[0][0] is original and seen[0][3] is original.message
        assert str(original.message) == "/stock.read red"
        assert seen[0][1:3] == (("stock", "read"), "red")
        assert seen[1][1:3] == (("lookup",), "blue")
        assert bot.send.await_count == 2
        assert bot.send.await_args.kwargs["message"] == "ok"
        assert not router.provider.calls
        router.scheduler.run.assert_not_awaited()
    finally:
        command.destroy()


async def test_uniperm_self_message_excluded(router, bot, event):
    self_event = event("self", user=42)
    assert (await router.dispatch(bot, self_event)).status == "denied"
    assert not router.provider.calls
    bot.send.assert_not_awaited()


async def test_observable_without_body_or_exception_text(router, bot, event):
    records = []
    sink = logger.add(
        lambda m: records.append(m.record),
        level="INFO",
        format="{message}",
        filter=lambda r: r["message"].startswith("strategy-router "),
    )
    demo = on_route("demo", "Demo", permission_node="router.use")

    @demo.handle()
    async def handle(event: Event):
        if "broken" in event.get_plaintext():
            raise LookupError("do-not-log-exception")
        await demo.finish("do-not-log-reply")

    router.registry.freeze()
    try:
        await router.dispatch(bot, event("do-not-log-body"), send=True)
        await router.dispatch(bot, event("broken"))
        await router.dispatch(bot, event("denied", user=999))
    finally:
        logger.remove(sink)
    text = "\n".join(r["message"] for r in records)
    assert "do-not-log" not in text
    assert "phase=decision result=matched" in text and "phase=delivery result=sent" in text
    assert "phase=turn result=done" in text and "route=demo" in text and "duration_ms=" in text
    assert "phase=failure result=LookupError" in text
    assert {r["level"].name for r in records} == {"INFO", "WARNING", "ERROR"}


@pytest.mark.parametrize(
    "options",
    [{"aliases": {"other"}}, {"force_whitespace": True}, {"priority": 2}, {"cmd": "a", "typo": 1}],
)
def test_command_options_are_explicit(router, options):
    with pytest.raises(TypeError):
        on_route("bad", "bad", permission_node="router.use", **options)
    assert not router.registry.snapshot()


@pytest.mark.parametrize(
    "cmd, aliases",
    [
        ("route", None),
        ("route cancel", None),
        ("test", {"route"}),
        ((), None),
        ("test", {("ok", "")}),
    ],
)
def test_reject_invalid_or_reserved_command(router, cmd, aliases):
    with pytest.raises(ValueError):
        on_route("invalid", "invalid", permission_node="router.use", cmd=cmd, aliases=aliases)
    assert not router.registry.snapshot()


async def test_route_dependencies_close_before_commit(router, bot, event):
    async def broken():
        yield "result"
        raise RuntimeError("cleanup failed")

    demo = on_route("demo", "demo", permission_node="router.use", affinity="sticky")

    @demo.handle()
    async def handler(value: Annotated[str, Depends(broken)]):
        from nonebot_plugin_strategy_router import RouteResult

        return RouteResult(value, "working")

    router.registry.freeze()
    result = await router.dispatch(bot, event("start"))
    assert result.status == "failed" and result.message != "result"
    await router.dispatch(bot, event("next"))
    assert len(router.provider.calls) == 2


async def test_rule_applies_to_sticky_and_direct_calls(router, bot, event):
    from nonebot_plugin_strategy_router import RouteResult

    async def allowed(event: Event):
        return event.get_plaintext() == "start"

    item = on_route("demo", "demo", permission_node="router.use", affinity="sticky", rule=allowed)
    calls = []

    @item.handle()
    async def run(event: Event):
        calls.append(event)
        return RouteResult("ok", "working")

    router.registry.freeze()
    original = event("start")
    assert (await router.dispatch(bot, original)).status == "working"
    assert (await router.dispatch(bot, event("skip"))).status == "no_match"
    assert (await router.dispatch(bot, event("skip"), route_id="demo")).status == "no_match"
    assert calls == [original] and len(router.provider.calls) == 1


async def test_dispatch_command_params(router, bot, event):
    seen = []

    async def rule(cmd: Annotated[tuple[str, ...] | None, Command()]):
        return cmd is None

    item = on_route("native", "native", permission_node="router.use", rule=rule)

    @item.handle()
    async def run(arg: Annotated[Message | None, CommandArg()]):
        seen.append(arg)
        await item.finish("ok")

    router.registry.freeze()
    result = await router.dispatch(bot, event("hello"))
    assert result.status == "done"
    assert seen == [None]


@pytest.mark.parametrize(
    "cmd, aliases",
    [("lookup", None), (("lookup",), None), ("other", {"stock:read"}), ("other", {("other",)})],
)
async def test_duplicate_prefix_never_registers_twice(
    router, bot, event, monkeypatch, cmd, aliases
):
    from nonebot import get_driver

    monkeypatch.setattr(TrieRule, "prefix", type(TrieRule.prefix)())
    monkeypatch.setattr(get_driver().config, "command_sep", {".", ":"})
    before = set(matchers[27])
    seen = []

    async def first():
        seen.append("first")

    try:
        on_route(
            "first",
            "first",
            permission_node="router.use",
            cmd=("stock", "read"),
            aliases={"lookup"},
            priority=27,
            handlers=[first],
        )
        with pytest.raises(ValueError, match="Duplicate command prefix"):
            on_route(
                "second",
                "second",
                permission_node="router.use",
                cmd=cmd,
                aliases=aliases,
                priority=27,
            )
        assert router.registry.get("second") is None
        assert "/other" not in TrieRule.prefix
        assert len(set(matchers[27]) - before) == 1
        router.registry.freeze()
        await handle_event(bot, event("/lookup foo"))
        assert seen == ["first"] and not router.provider.calls
    finally:
        for command in set(matchers[27]) - before:
            command.destroy()


async def test_failed_cleanup_never_arms_confirmation(router, bot, event, monkeypatch):
    from nonebot_plugin_strategy_router import RouteDecision

    async def resource():
        yield True
        raise RuntimeError("cleanup failed")

    async def rule(ok: Annotated[bool, Depends(resource)]):
        return ok

    async def run():
        return "ok"

    for key in ("a", "b"):
        on_route(key, key, permission_node="router.use", rule=rule, handlers=[run])
    router.registry.freeze()
    decide = AsyncMock(return_value=RouteDecision.ambiguous())
    monkeypatch.setattr(router.provider, "decide", decide)
    assert (await router.dispatch(bot, event("either"))).status == "failed"
    assert not router.controller.prompts.saved
    await router.dispatch(bot, event("next"))
    assert decide.await_count == 2


async def test_prompt_commit_error_releases_original(router, bot, event, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError

    from nonebot_plugin_strategy_router import RouteDecision

    async def run():
        return "ok"

    for key in ("a", "b"):
        on_route(key, key, permission_node="router.use", handlers=[run])
    router.registry.freeze()
    monkeypatch.setattr(
        router.provider, "decide", AsyncMock(return_value=RouteDecision.ambiguous())
    )
    monkeypatch.setattr(router.store, "commit", AsyncMock(side_effect=SQLAlchemyError()))
    assert (await router.dispatch(bot, event("either"))).status == "unavailable"
    assert not router.controller.prompts.saved


async def test_restored_confirmation_rebuilds_command_state(make, bot, event):
    from nonebot_plugin_strategy_router import RouteDecision

    provider = RulesProvider()
    provider.decide = AsyncMock(return_value=RouteDecision.ambiguous())
    seen = []

    async def handle(event: Event, arg: Annotated[Message | None, CommandArg()]):
        seen.append((event.get_plaintext(), arg))
        return "ok"

    def start():
        return make(
            ("a", handle), ("b", handle), provider=provider, strategy_router_persist_events=True
        )

    first = start()
    original = event("either")
    result = await first.dispatch(bot, original, send=True)
    assert result.status == "ambiguous" and result.delivery == "sent"
    await first.aclose()
    restored = start()
    result = await restored.dispatch(bot, event("2"))
    assert result.status == "done" and result.route_id == "b"
    assert seen == [("either", None)]
    provider.decide.assert_awaited_once()
