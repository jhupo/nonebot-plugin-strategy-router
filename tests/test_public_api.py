"""Contract tests for third-party route authors using the public entry point."""

from inspect import Parameter, signature
from typing import Annotated

import pytest
from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import MessageSegment
from nonebot.params import Depends
from nonebot.rule import TrieRule, command

from nonebot_plugin_strategy_router import RouteContext, RouteDecision, RouteResult, RouteSpec, on_route
from nonebot_plugin_strategy_router.commands import direct


def test_public_signature_tracks_route_spec(router):
    params = signature(on_route).parameters
    assert not any(p.kind is Parameter.VAR_KEYWORD for p in params.values())
    assert RouteSpec.model_fields.keys() <= params.keys()
    defaults = {k: params[k].default for k, v in RouteSpec.model_fields.items() if not v.is_required()}
    route = on_route("demo", "Demo", permission_node="router.use")
    assert route.spec == RouteSpec(route_id="demo", description="Demo", permission_node="router.use", **defaults)
    assert route.type == "message" and route.command_matcher is None
    notice = on_route("notice", "Notice", permission_node="router.use", event_types={"notice"})
    assert notice.type == "notice"
    both = on_route("both", "Both", permission_node="router.use", event_types={"message", "notice"})
    assert both.type == ""


@pytest.mark.parametrize(
    "options", [{"priority": "1"}, {"block": 1}, {"temp": "true"}, {"expire_time": 1}, {"force_whitespace": 1}]
)
def test_invalid_command_never_registers(router, options):
    with pytest.raises(TypeError):
        on_route("stock", "Stock", permission_node="router.use", cmd="stock", **options)
    assert not router.registry.snapshot()


def test_failed_native_registration_can_be_retried(router, monkeypatch):
    monkeypatch.setattr(TrieRule, "prefix", type(TrieRule.prefix)())
    command("existing")

    def fail(cmd, **kwargs):
        command(cmd, *kwargs["aliases"])
        raise RuntimeError("native registration failed")

    def register():
        return on_route("stock", "Stock", permission_node="router.use", cmd="stock", aliases={"lookup"})

    with monkeypatch.context() as patch:
        patch.setattr(direct, "on_command", fail)
        with pytest.raises(RuntimeError, match="native registration failed"):
            register()
    assert not router.registry.snapshot()
    assert set(TrieRule.prefix) == {"/existing"}
    route = register()
    try:
        assert route.command_matcher.module_name == __name__
        assert set(TrieRule.prefix) == {"/existing", "/lookup", "/stock"}
    finally:
        route.command_matcher.destroy()


async def test_skip_is_not_a_successful_switch(router, bot, event):
    first = on_route("first", "First", permission_node="router.use")
    second = on_route("second", "Second", permission_node="router.use")

    @first.handle()
    async def work():
        return RouteResult("working", "working")

    @second.handle()
    async def skip():
        second.skip()

    router.registry.freeze()
    before = await router.dispatch(bot, event(), route_id="first")
    skipped = await router.dispatch(bot, event(), route_id="second")
    assert skipped.status == "no_match" and skipped.task_id is None
    assert (await router.dispatch(bot, event(), route_id="first")).task_id == before.task_id


async def test_skipped_handler_does_not_leak_a_staged_reply(router, bot, event):
    route = on_route("skip", "Skip", permission_node="router.use")

    @route.handle()
    async def skip():
        await route.send("discard me")
        route.skip()

    @route.handle()
    async def fallback():
        await route.finish("fallback")

    router.registry.freeze()
    result = await router.dispatch(bot, event())
    assert (result.status, result.message) == ("done", "fallback")


async def test_nested_dependency_can_consume_a_previous_attachment(router, bot, event):
    route = on_route("report", "Report", permission_node="router.use", accepts={"text", "file"})
    seen = []

    async def attachment(ctx: RouteContext):
        return ctx.attachments[0]

    async def inspect_file(value: Annotated[object, Depends(attachment)]):
        seen.append(value)

    @route.handle(parameterless=[Depends(inspect_file)])
    async def run(incoming: Event):
        assert incoming is follow
        await route.finish("ok")

    router.registry.freeze()
    upload = event([MessageSegment("file", {"name": "example"})])
    assert (await router.dispatch(bot, upload)).status == "clarify"
    follow = event("Report")
    assert (await router.dispatch(bot, follow)).message == "ok"
    assert seen[0].previous and seen[0].segment is upload.message[0]


@pytest.mark.parametrize("action", ["got", "receive"])
def test_global_waiters_rejected_at_declaration(router, action):
    route = on_route("demo", "Demo", permission_node="router.use")
    with pytest.raises(NotImplementedError, match="need_input"):
        getattr(route, action)("field")
    assert not route.handlers


@pytest.mark.parametrize("action", ["pause", "reject", "reject_arg", "reject_receive"])
async def test_native_suspension_cannot_commit_a_reply(router, bot, event, action):
    route = on_route("demo", "Demo", permission_node="router.use")

    @route.handle()
    async def wait():
        await route.send("discard")
        await getattr(route, action)("field")

    router.registry.freeze()
    result = await router.dispatch(bot, event())
    assert result.status == "failed" and result.task_id is None and result.message != "discard"


async def test_failed_rule_cleanup_cannot_resume_a_waiting_task(router, bot, event, monkeypatch):
    async def resource(incoming: Event):
        yield True
        if incoming.get_plaintext() == "resume":
            raise RuntimeError("cleanup failed")

    async def rule(ok: Annotated[bool, Depends(resource)]):
        return ok

    report = on_route("report", "Report", permission_node="router.use", accepts={"text", "file"})
    work = on_route("work", "Work", permission_node="router.use", rule=rule)

    @report.handle()
    async def ask():
        return RouteResult("upload", "need_input", missing=("file",))

    @work.handle()
    async def run():
        return RouteResult("working", "working")

    async def decide(*, state, options):
        return RouteDecision.matched(next(k for k, v in options.items() if v.action == "resume"))

    monkeypatch.setattr(router.provider, "decide", decide)
    router.registry.freeze()
    await router.dispatch(bot, event("report"), route_id="report")
    current = await router.dispatch(bot, event("work"), route_id="work")
    assert (await router.dispatch(bot, event("resume"))).status == "failed"
    assert (await router.dispatch(bot, event("next"), route_id="work")).task_id == current.task_id


@pytest.mark.parametrize("options", [{"state": []}, {"formats": [" "]}, {"requires": [""]}])
def test_invalid_route_options_are_rejected_before_registration(router, options):
    with pytest.raises((TypeError, ValueError)):
        on_route("report", "Report", permission_node="router.use", **options)
    assert not router.registry.snapshot()


@pytest.mark.parametrize("missing", ["file", (" ",), (1,)])
def test_missing_fields_cannot_silently_split_into_characters(missing):
    with pytest.raises(TypeError, match="missing"):
        RouteResult("upload", "need_input", missing=missing)


async def test_cannot_wait_for_an_unsupported_attachment(router, bot, event):
    route = on_route("report", "Report", permission_node="router.use")

    @route.handle()
    async def ask():
        return RouteResult("upload", "need_input", missing=("file",))

    router.registry.freeze()
    result = await router.dispatch(bot, event())
    assert result.status == "failed" and result.task_id is None and result.message != "upload"
