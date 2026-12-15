"""Opt-in native command entry. Never classify commands or change a chat task."""

import asyncio
import time
from uuid import uuid4

from nonebot import get_driver, on_command
from nonebot.adapters import Bot, Event
from nonebot.rule import TrieRule
from nonebot.typing import T_State

from ..events.attachments import expired
from ..events.messages import capture
from ..events.permission import Access
from ..services.execution import invoke
from ..services.selection import compatible
from ..types import RouteContext


def check_prefixes(cmd, aliases):
    """Reject collisions before registering either the route or the native matcher."""
    config = get_driver().config
    seen = set()
    for name in (cmd, *(aliases or ())):
        parts = (name,) if isinstance(name, str) else name
        separators = config.command_sep if len(parts) > 1 else ("",)
        for start in config.command_start:
            for sep in separators:
                prefix = start + sep.join(parts)
                if prefix in seen or prefix in TrieRule.prefix:
                    raise ValueError(f"Duplicate command prefix: {prefix!r}")
                seen.add(prefix)
    return seen


def bind_command(route, cmd, rule, aliases, force_whitespace, depth, **kwargs):
    prefixes = check_prefixes(cmd, aliases)

    async def run(bot: Bot, event: Event, state: T_State):
        from ..lifecycle import runtime

        spec = route.spec
        if not runtime or runtime.registry.get(spec.route_id) is not route:
            return
        started = time.monotonic()
        turn = uuid4().hex
        status = "denied"
        try:
            access = Access(bot, event, runtime.config.strategy_router_tenant)
            if not await access.authenticate() or not await access.permits(route):
                return
            request = capture(event)
            if not compatible(route, request) or expired(request.attachments, runtime.store.now()):
                status = "incompatible"
                return
            ctx = RouteContext(
                spec.route_id,
                turn,
                turn,
                (),
                (),
                request.attachments,
                asyncio.Event(),
                text=request.text,
                input_schema=spec.input_schema,
            )
            local = route()
            local.state.update(state)
            result = await invoke(local, bot, request, ctx, access.matches.stack, {})
            if result.status not in ("done", "failed"):
                status = "unsupported_status"
                return
            if not await access.recheck() or not await access.permits(route):
                return
            status = result.status
            if result.display_text is not None:
                await command.send(result.display_text)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:
            status = "failed"
            runtime.metrics.record("failure", type(exc.__cause__ or exc).__name__, turn=turn, route=spec.route_id)
        finally:
            runtime.metrics.record("command", status, turn=turn, route=spec.route_id, start=started)

    try:
        command = on_command(
            cmd,
            rule=rule,
            aliases=aliases,
            force_whitespace=force_whitespace,
            handlers=[run],
            _depth=depth + 1,
            **kwargs,
        )
    except Exception:
        # NoneBot installs command prefixes before building the matcher.
        for prefix in prefixes:
            if prefix in TrieRule.prefix:
                del TrieRule.prefix[prefix]
        raise
    return command
