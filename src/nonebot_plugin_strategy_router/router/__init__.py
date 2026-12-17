import asyncio
import time
from dataclasses import replace

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.typing import T_State
from sqlalchemy.exc import SQLAlchemyError

from ..errors import ExtensionError, Rejected, StaleTurn
from ..i18n import msg, t
from ..runtime.delivery import deliver
from ..runtime.scheduler import Scheduler
from ..storage.event import encode
from ..storage.models import Conversation
from ..storage.tasks import has_work
from ..types import DispatchResult
from .binding import Access
from .context import capture
from .controller import TurnController
from .selector import RouteSelector
from .task import TaskService


class Router:
    def __init__(self, registry, extension, store):
        self.config = store.config
        self.registry = registry
        self.extension = extension
        self.store = store
        self.scheduler = Scheduler(store)

        self.tasks = TaskService(store, registry, self.scheduler)
        self.controller = TurnController(RouteSelector(registry, extension, store, self.tasks.interactions), self.tasks)
        self.recovery = None

    async def aclose(self):
        if self.scheduler.closed:
            return
        if self.recovery:
            self.recovery.cancel()
            await asyncio.gather(self.recovery, return_exceptions=True)
        await self.scheduler.close()
        await self.extension.on_shutdown()

    async def list_routes(self, bot, event):
        access = Access(bot, event, self.store)
        try:
            if not self.config.strategy_router_enabled or not await access.authenticate(event_id="list"):
                return ()
            return tuple([b.spec for b in access.candidates(self.registry) if await access.permits(b)])
        except Exception as exc:
            logger.info("strategy-router phase={} result={}", "list_routes", type(exc).__name__)
            return ()

    async def dispatch(
        self,
        bot,
        event,
        *,
        route_id=None,
        event_id=None,
        operation="",
        argument="",
        choice=None,
        send=False,
        replay=None,
        automatic=False,
        state=None,
    ):
        if not self.config.strategy_router_enabled or self.scheduler.closed:
            return DispatchResult("disabled", accepted=False)
        started = time.monotonic()
        try:
            access = Access(bot, event, self.store)
            if not await access.authenticate(event_id=event_id):
                logger.warning("strategy-router phase={} result={}", "admission", "denied")
                return DispatchResult("denied", accepted=False)
            identity = access.identity
            ambient = replay.payload.get("ambient", False) if replay else automatic and not event.is_tome()
            if ambient and access.policy.trigger != "all":
                return DispatchResult("ignored", accepted=False)
            request = capture(event, bot=bot, target=route_id, state=state)
            if ambient:
                request = replace(request, ambient=True)
            if choice and route_id:
                raise ValueError("Choice and explicit route are exclusive")
            if operation or choice:
                request = replace(
                    request, operation=operation, choice=choice, text=argument if operation else request.text
                )
            elif not request.notice and not request.text and not request.attachments and not route_id:
                return DispatchResult("empty", accepted=False)
            if replay:
                if request.text != replay.payload.get("text"):
                    return DispatchResult("invalid")
                request = replace(request, target=replay.payload["target"])
            if (
                not access.policy.routes
                and not request.target
                and (not (operation or choice) or not await has_work(self.store, identity.scope, operation))
            ):
                return DispatchResult("ignored", accepted=False)
            if request.target and request.target not in access.policy.routes:
                return DispatchResult("denied", accepted=False)
            if replay and (
                identity.scope != replay.scope or identity.event_key != replay.id or replay.policy != identity.policy
            ):
                logger.warning("strategy-router phase={} result={}", "admission", "denied")
                return DispatchResult("denied", accepted=False)
            if request.notice:
                send = False
            await self.store.ensure(access.source.namespace)
            if operation == "cancel":
                return await self.tasks.cancel(access)
            payload = encode(
                bot,
                event,
                request,
                self.config.strategy_router_persist_events and send and identity.stable and not (operation or choice),
            )

            if payload and event_id is not None:
                # Replay must use the same stable event ID supplied by the trusted host.
                payload["event_id"] = event_id

            if access.policy.conversation != "personal":
                await self.store.ensure(access.policy.history)

            async def execute(claim, stop):
                claim.access = access
                before = claim.pending
                try:
                    return await self._execute(claim, stop, access, request, payload, send)
                finally:
                    if not claim.committed:
                        self.controller.prompts.rollback(claim, before)

            result = await self.scheduler.run(identity, execute, payload=payload, replay=replay)
            logger.info(
                "strategy-router phase=turn result={} route={} duration_ms={:.1f}",
                result.status,
                result.route_id,
                (time.monotonic() - started) * 1000,
            )
            if result.status == "timeout" and not result.turn_id and result.message and send:
                return await self.respond(bot, event, result, send)
            return result
        except Rejected as exc:
            logger.warning("strategy-router phase={} result={}", "admission", exc.status)
            return await self.respond(
                bot,
                event,
                DispatchResult(exc.status, t(exc.key) if exc.key else None),
                send and event.get_type() == "message",
            )
        except (TypeError, ValueError):
            logger.warning("strategy-router phase={} result={}", "admission", "invalid")
            return DispatchResult("invalid")
        except SQLAlchemyError:
            logger.error("strategy-router phase={} result={}", "failure", "storage")
            return await self.respond(
                bot,
                event,
                DispatchResult("unavailable", msg.error.storage()),
                send and event.get_type() == "message",
            )
        except Exception as exc:
            logger.error("strategy-router phase={} result={}", "failure", type(exc).__name__)
            return DispatchResult("unavailable")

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
            result = DispatchResult(exc.status, t(exc.key))
        except ExtensionError:
            logger.error("strategy-router phase={} result={}", "failure", "extension_error")
            result = DispatchResult("extension_error", msg.error.provider())
        except SQLAlchemyError:
            raise
        except Exception as exc:
            logger.error("strategy-router phase={} result={}", "failure", type(exc.__cause__ or exc).__name__)
            result = DispatchResult("failed", msg.error.failed())
        if stop.is_set() or asyncio.current_task().cancelling():
            raise StaleTurn
        result = replace(result, turn_id=claim.turn.id)
        new_prompt = claim.pending and (not pending_before or pending_before["token"] != claim.pending["token"])
        if new_prompt and result.status not in {"confirm", "ambiguous", "clarify"}:
            # A rule dependency may fail on exit after a prompt was staged.
            self.controller.prompts.rollback(claim, pending_before)
        elif new_prompt and send:
            claim.pending = {**claim.pending, "ready": False, "prompt": claim.turn.id}
        if result.status in ("failed", "denied", "unavailable", "timeout"):
            claim.task = claim.history = claim.interaction = None
            claim.clear = claim.pause = False
        if claim.task and claim.task.status == "waiting_input" and result.message is not None and send:
            claim.task.details = {**claim.task.details, "prompt": claim.turn.id}
        if (
            claim.pending
            and claim.pending.get("actor") == access.source.actor
            and result.status in ("confirm", "ambiguous", "clarify")
        ):
            result = replace(result, token=claim.pending["token"])
        await self.store.commit(claim, result, deliver=send, target=payload)
        self.tasks.interactions.committed(claim)
        self.controller.prompts.committed(claim, pending_before)
        if send and result.message is not None:
            await self.store.verify(claim)

            async def sender(message):
                if not await access.can_deliver(self.registry, result.route_id):
                    raise StaleTurn
                return await access.bot.send(access.event, message)

            status = await deliver(self.store, claim.turn.id, sender, result.message)
            logger.info("strategy-router phase={} result={}", "delivery", status)
            result = replace(result, delivery=status)
        return result

    async def respond(self, bot, event, result, send):
        if send and result.message is not None:
            try:
                await bot.send(event, result.message)
            except Exception:
                logger.info("strategy-router phase={} result={}", "delivery", "unknown")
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
    choice: tuple[str, str | int] | None = None,
    state: T_State | None = None,
) -> DispatchResult:
    """Submit a trusted native event. By default the host owns the reply."""
    from ..lifecycle import runtime

    if runtime is None:
        return DispatchResult("disabled", accepted=False)
    return await runtime.dispatch(
        bot,
        event,
        route_id=route_id,
        event_id=event_id,
        send=send,
        choice=choice,
        state=state,
    )


async def list_routes(bot: Bot, event: Event):
    from ..lifecycle import runtime

    if runtime is None:
        return ()
    return await runtime.list_routes(bot, event)


async def _access(bot, event):
    from ..lifecycle import runtime

    if runtime is None:
        return None
    access = Access(bot, event, runtime.store)
    if await access.authenticate():
        return runtime, access
    return None


async def list_tasks(bot: Bot, event: Event):
    if pair := await _access(bot, event):
        return await pair[0].tasks.visible(pair[1])
    return ()


async def get_active_task(bot: Bot, event: Event):
    if pair := await _access(bot, event):
        tasks = await pair[0].tasks.visible(pair[1], active=True)
        return tasks[0] if tasks else None
    return None


async def pending_choice(bot: Bot, event: Event):
    if pair := await _access(bot, event):
        runtime, access = pair
        async with runtime.store.tx() as db:
            c = await db.get(Conversation, access.identity.scope)
            if (
                c
                and c.pending
                and c.pending.get("actor") == access.source.actor
                and c.pending.get("kind") not in (None, "files")
            ):
                return c.pending["kind"], c.pending["token"]
    return None


async def _operate(bot, event, operation, argument="", choice=None):
    from ..lifecycle import runtime

    if runtime is None:
        return DispatchResult("disabled", accepted=False)
    return await runtime.dispatch(bot, event, operation=operation, argument=argument, choice=choice)


async def cancel_task(bot: Bot, event: Event):
    return await _operate(bot, event, "cancel")


async def pause_task(bot: Bot, event: Event):
    return await _operate(bot, event, "pause")


async def resume_task(bot: Bot, event: Event, task_id: str):
    return await _operate(bot, event, "resume", task_id)


async def forget_tasks(bot: Bot, event: Event, *, token: str | None = None):
    return await _operate(bot, event, "forget", choice=(token, "confirm") if token is not None else None)
