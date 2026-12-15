import asyncio
import time
from dataclasses import replace

from nonebot.adapters import Bot, Event
from nonebot.typing import T_State
from sqlalchemy.exc import SQLAlchemyError

from .errors import ProviderError, Rejected, StaleTurn
from .events.messages import capture, is_command
from .events.permission import Access
from .events.persistence import encode
from .i18n import command_name, msg, t
from .services.controller import TurnController
from .services.delivery import deliver
from .services.scheduler import Scheduler
from .services.selection import RouteSelector
from .services.tasks import TaskService
from .services.telemetry import Telemetry
from .types import TurnResult


class Router:
    def __init__(self, registry, provider, store):
        self.config = store.config
        self.registry = registry
        self.provider = provider
        self.store = store
        self.scheduler = Scheduler(store)
        self.metrics = Telemetry()
        self.tasks = TaskService(store, registry, self.scheduler)
        self.controller = TurnController(RouteSelector(registry, provider, store, self.metrics), self.tasks)
        self.recovery = None

    async def aclose(self):
        if self.scheduler.closed:
            return
        if self.recovery:
            self.recovery.cancel()
            await asyncio.gather(self.recovery, return_exceptions=True)
        await self.scheduler.close()
        await self.provider.aclose()

    async def list_routes(self, bot, event):
        access = Access(bot, event, self.config.strategy_router_tenant)
        try:
            if not self.config.strategy_router_enabled or not await access.authenticate(event_id="list"):
                return ()
            return tuple([b.spec for b in self.registry.snapshot() if await access.permits(b)])
        except Exception as exc:
            self.metrics.record("list_routes", type(exc).__name__)
            return ()

    async def dispatch(
        self,
        bot,
        event,
        *,
        route_id=None,
        event_id=None,
        command=False,
        control: tuple[str, str] | None = None,
        send=False,
        accepted=None,
        replay=None,
        state=None,
    ):
        if not self.config.strategy_router_enabled or self.scheduler.closed:
            return TurnResult("disabled")
        started = time.monotonic()
        try:
            request = capture(event, target=route_id, state=state)
            if command:
                from .commands import from_text

                control = from_text(request.text)
            if control is not None:
                action, argument = control if not request.attachments else ("invalid", "")
                request = replace(request, command=action, text=argument)
            elif not request.notice:
                if is_command(bot, request, self.config.strategy_router_command):
                    return TurnResult("ignored")
                if not request.text and not request.attachments and not route_id:
                    # Ignore empty mentions before admission, without consuming a pending prompt.
                    return TurnResult("empty", msg.command.empty(command=command_name()))
            if replay:
                if replay.payload.get("command") or request.text != replay.payload.get("text"):
                    return TurnResult("invalid")
                request = replace(request, target=replay.payload["target"])
            access = Access(bot, event, self.config.strategy_router_tenant)
            if not await access.authenticate(
                request.command + ":" + request.text + ":" + str(request.attachments), event_id
            ):
                self.metrics.record("admission", "denied", start=started)
                return TurnResult("denied")
            identity = access.identity
            if replay and (identity.scope != replay.scope or identity.event_key != replay.id):
                self.metrics.record("admission", "denied", start=started)
                return TurnResult("denied")
            if request.notice:
                send = False
            if request.command == "invalid":
                from .commands import command as controls

                self.metrics.record("control", "invalid", start=started)
                if accepted:
                    accepted()
                return await self.respond(
                    bot,
                    event,
                    TurnResult("invalid", controls.get_help()),
                    send,
                )
            if request.command in ("cancel", "tasks", "status"):
                result = await self.tasks.immediate(access, request.command, accepted)
                self.metrics.record("control", result.status, start=started)
                return await self.respond(bot, event, result, send)
            payload = encode(
                bot,
                event,
                request,
                self.config.strategy_router_persist_events and send and identity.stable,
            )

            if payload and event_id is not None:
                # Replay must use the same stable event ID supplied by the trusted host.
                payload["event_id"] = event_id

            async def execute(claim, stop):
                before = claim.pending
                try:
                    return await self._execute(claim, stop, access, request, payload, send)
                finally:
                    if not claim.committed:
                        self.controller.prompts.rollback(claim, before)

            result = await self.scheduler.run(identity, execute, payload=payload, replay=replay, accepted=accepted)
            self.metrics.record("turn", result.status, turn=result.turn_id, route=result.route_id, start=started)
            if result.status == "timeout" and result.message and send:
                return await self.respond(bot, event, result, send)
            return result
        except Rejected as exc:
            self.metrics.record("admission", exc.status, start=started)
            return await self.respond(
                bot,
                event,
                TurnResult(exc.status, t(exc.key) if exc.key else None),
                send and event.get_type() == "message",
            )
        except (TypeError, ValueError):
            self.metrics.record("admission", "invalid", start=started)
            return TurnResult("invalid")
        except SQLAlchemyError:
            self.metrics.record("failure", "storage")
            return await self.respond(
                bot,
                event,
                TurnResult("unavailable", msg.error.storage()),
                send and event.get_type() == "message",
            )
        except Exception as exc:
            self.metrics.record("failure", type(exc).__name__)
            return TurnResult("unavailable")

    async def _execute(self, claim, stop, access, request, payload, send):
        pending_before = claim.pending
        try:
            async with access.matches.stack:
                result = await self.controller.handle(claim, access, request, stop)
        except StaleTurn:
            raise
        except Rejected as exc:
            if exc.status in ("denied", "unavailable"):
                claim.pending = None
            result = TurnResult(exc.status, t(exc.key))
        except ProviderError:
            self.metrics.record("failure", "provider_error", turn=claim.turn.id)
            result = TurnResult("provider_error", msg.error.provider())
        except SQLAlchemyError:
            raise
        except Exception as exc:
            self.metrics.record("failure", type(exc.__cause__ or exc).__name__, turn=claim.turn.id)
            result = TurnResult("failed", msg.error.failed())
        if stop.is_set() or asyncio.current_task().cancelling():
            raise StaleTurn
        result = replace(result, turn_id=claim.turn.id)
        new_prompt = claim.pending and (not pending_before or pending_before["token"] != claim.pending["token"])
        if new_prompt and result.status not in {"confirm", "ambiguous", "clarify"}:
            # A rule dependency may fail on exit after a prompt was staged.
            self.controller.prompts.rollback(claim, pending_before)
        elif new_prompt and send:
            claim.pending = {**claim.pending, "ready": False, "prompt": claim.turn.id}
        await self.store.commit(claim, result, deliver=send, target=payload)
        self.controller.prompts.committed(claim, pending_before)
        if send and result.message is not None:
            await self.store.verify(claim)

            async def sender(message):
                return await access.bot.send(access.event, message)

            status = await deliver(self.store, claim.turn.id, sender, result.message)
            self.metrics.record("delivery", status, turn=result.turn_id, route=result.route_id)
            result = replace(result, delivery=status)
        return result

    async def respond(self, bot, event, result, send):
        if send and result.message is not None:
            try:
                await bot.send(event, result.message)
            except Exception:
                self.metrics.record("delivery", "unknown", turn=result.turn_id, route=result.route_id)
                return replace(result, status="delivery_unknown", delivery="unknown")
            return replace(result, delivery="sent")
        return result


async def dispatch(
    bot: Bot,
    event: Event,
    *,
    route_id: str | None = None,
    event_id: str | None = None,
    send: bool = False,
    command: bool = False,
    state: T_State | None = None,
) -> TurnResult:
    """Submit a trusted native event. By default the host owns the reply."""
    from .lifecycle import runtime

    if runtime is None:
        return TurnResult("disabled")
    if command and route_id is not None:
        raise ValueError("A control command cannot target a route")
    return await runtime.dispatch(
        bot,
        event,
        route_id=route_id,
        event_id=event_id,
        send=send,
        command=command,
        state=state,
    )


async def list_routes(bot: Bot, event: Event):
    from .lifecycle import runtime

    if runtime is None:
        return ()
    return await runtime.list_routes(bot, event)
