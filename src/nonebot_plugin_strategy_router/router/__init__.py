import asyncio
from contextlib import suppress
from dataclasses import replace

from nonebot.adapters import Bot, Event
from nonebot.typing import T_State
from sqlalchemy.exc import SQLAlchemyError

from ..errors import ExtensionError, Rejected, StaleTurn
from ..i18n import msg, t
from ..runtime.log import emit, received, timed, trace_dispatch
from ..runtime.scheduler import Scheduler
from ..storage import queue
from ..storage.event import encode, plain_event
from ..storage.models import Conversation
from ..storage.tasks import has_work
from ..types import DispatchResult
from .batch import DEADLINE, Windows
from .binding import Access
from .confirmation import PendingPrompts
from .context import capture
from .controller import TurnController
from .selector import RouteSelector


class Router:
    def __init__(self, registry, extension, store):
        self.config = store.config
        self.registry = registry
        self.extension = extension
        self.store = store
        self.scheduler = Scheduler(store)
        self.prompts = PendingPrompts(store)
        self.controller = TurnController(RouteSelector(registry, extension, store), self.prompts)
        self.recovery = None
        self.windows = Windows(self)
        self._running_handlers: set[asyncio.Task] = set()
        self._cleanup_tasks: set[asyncio.Task] = set()
        self._closing = False

    def _schedule_cleanup(self, stack, *, route_id: str, turn_id: str) -> None:
        async def close_stack() -> None:
            try:
                await stack.aclose()
            except Exception as exc:
                emit(
                    "handler",
                    "cleanup_failed",
                    level="ERROR",
                    route=route_id,
                    turn_id=turn_id,
                    error=type(exc).__name__,
                )

        with suppress(RuntimeError):
            cleanup = asyncio.get_running_loop().create_task(close_stack())
            self._cleanup_tasks.add(cleanup)
            cleanup.add_done_callback(self._cleanup_tasks.discard)

    def _spawn_handler(self, prepared) -> asyncio.Task:
        started = False

        async def runner() -> None:
            nonlocal started
            started = True
            try:
                with timed(
                    "handler",
                    route=prepared.route_id,
                    action=prepared.action,
                    task_id=prepared.task_id,
                    turn_id=prepared.turn_id,
                ) as fields:
                    await prepared.matcher.execute(
                        prepared.bot,
                        prepared.event,
                        prepared.context,
                        prepared.stack,
                        prepared.cache,
                    )
                    fields["result"] = "done"
            except asyncio.CancelledError:
                emit("handler", "cancelled", route=prepared.route_id, turn_id=prepared.turn_id)
                raise
            except Exception as exc:
                emit(
                    "handler",
                    "failed",
                    level="ERROR",
                    route=prepared.route_id,
                    turn_id=prepared.turn_id,
                    error=type(exc).__name__,
                )
            finally:
                try:
                    await asyncio.shield(prepared.stack.aclose())
                except Exception as exc:
                    emit(
                        "handler",
                        "cleanup_failed",
                        level="ERROR",
                        route=prepared.route_id,
                        turn_id=prepared.turn_id,
                        error=type(exc).__name__,
                    )

        task = asyncio.create_task(runner(), name=f"strategy-router:{prepared.route_id}:{prepared.turn_id[:8]}")
        self._running_handlers.add(task)

        def on_done(done_task: asyncio.Task) -> None:
            self._running_handlers.discard(done_task)
            if not started:
                self._schedule_cleanup(prepared.stack, route_id=prepared.route_id, turn_id=prepared.turn_id)
            if not done_task.cancelled():
                with suppress(Exception):
                    done_task.exception()

        task.add_done_callback(on_done)
        return task

    async def aclose(self):
        if self._closing:
            return
        self._closing = True
        self.scheduler.closed = True
        if self.recovery:
            self.recovery.cancel()
            await asyncio.gather(self.recovery, return_exceptions=True)
        await self.windows.close()
        await self.scheduler.close()
        if self._running_handlers:
            handlers = tuple(self._running_handlers)
            for task in handlers:
                task.cancel()
            await asyncio.gather(*handlers, return_exceptions=True)
        while self._cleanup_tasks:
            await asyncio.gather(*tuple(self._cleanup_tasks), return_exceptions=True)
        await self.extension.on_shutdown()

    async def list_routes(self, bot, event):
        access = Access(bot, event, self.store)
        try:
            if not self.config.strategy_router_enabled or not await access.authenticate(event_id="list"):
                return ()
            return tuple([b.spec for b in access.candidates(self.registry) if await access.permits(b)])
        except Exception as exc:
            emit("list_routes", "failed", error=type(exc).__name__, level="ERROR")
            return ()

    async def _cancel_pending(self, access):
        turn = await queue.admit(self.store, access.identity, cancel_current=True, access=access)
        emit("admission", "allowed", turn_id=turn.id, operation="cancel")
        self.scheduler.interrupt(turn)
        self.prompts.discard(turn.scope, turn.epoch + int(access.identity.shared and not access.identity.admin))
        if turn.status == "idle":
            return DispatchResult("idle", msg.task.idle()), turn.seq
        return DispatchResult("cancelled", msg.task.cancelled()), turn.seq

    @trace_dispatch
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
        if not self.config.strategy_router_enabled or self.scheduler.closed or self._closing:
            received(bot, event)
            emit("admission", "disabled", reason="closed" if self.scheduler.closed else "disabled")
            return DispatchResult("disabled", accepted=False)
        arrival = asyncio.get_running_loop().time()
        position = next(self.windows.sequence)
        ambient = False
        try:
            ambient = (
                replay.payload["ambient"]
                if replay
                else automatic
                and event.get_type() == "message"
                and not (route_id or operation or choice or event.is_tome())
            )
            access = Access(bot, event, self.store)
            if not await access.authenticate(event_id=event_id, log_received=True):
                emit("admission", "denied", reason="invalid_source", level="WARNING")
                return DispatchResult("denied", accepted=False)
            identity = access.identity
            policy = access.policy
            emit(
                "binding",
                "resolved",
                groups=list(policy.groups),
                trigger=policy.trigger,
                batch=policy.batch,
                mode="direct" if policy.direct else "auto",
                conversation=policy.conversation,
                turn_id=identity.event_key,
            )
            ambient = ambient and not access.source.private
            if ambient and access.policy.trigger != "all":
                emit("admission", "ignored", reason="not_addressed")
                return DispatchResult("ignored", accepted=False)
            request = capture(event, bot=bot, target=route_id, state=state)
            emit(
                "input",
                "captured",
                level="DEBUG",
                has_text=bool(request.text),
                attachments=len(request.attachments),
                images=len(request.images),
                notice=bool(request.notice),
            )
            if ambient:
                request = replace(request, ambient=True)
            if choice and route_id:
                raise ValueError("Choice and explicit route are exclusive")
            if operation or choice:
                request = replace(
                    request, operation=operation, choice=choice, text=argument if operation else request.text
                )
            elif not request.notice and not request.text and not request.attachments and not route_id:
                emit("admission", "empty", reason="empty_input")
                return DispatchResult("empty", accepted=False)
            if replay:
                if request.text != replay.payload.get("text"):
                    emit("admission", "invalid", reason="replay_input_changed")
                    return DispatchResult("invalid", accepted=not ambient)
                request = replace(request, target=replay.payload["target"])
            if (
                not access.policy.routes
                and not request.target
                and (not (operation or choice) or not await has_work(self.store, identity.scope, operation))
            ):
                emit("admission", "ignored", reason="no_routes")
                return DispatchResult("ignored", accepted=False)
            if request.target and request.target not in access.policy.routes:
                emit("admission", "denied", reason="target_not_bound")
                return DispatchResult("denied", accepted=False)
            if replay and (
                identity.scope != replay.scope or identity.event_key != replay.id or replay.policy != identity.policy
            ):
                emit("admission", "denied", reason="replay_scope_changed", level="WARNING")
                return DispatchResult("denied", accepted=False)
            if request.notice:
                send = False
            await self.store.ensure(access.source.namespace)
            if operation == "cancel":
                result, before = await self._cancel_pending(access)
                await self.windows.interrupt(identity, before)
                return result
            batching = ambient and not replay and policy.batch != "off" and not policy.direct
            payload = encode(
                bot,
                event,
                request,
                self.config.strategy_router_persist_events
                and send
                and identity.stable
                and not (operation or choice or (batching and not plain_event(event))),
            )

            if payload and event_id is not None:
                # Replay must use the same stable event ID supplied by the trusted host.
                payload["event_id"] = event_id

            if access.policy.conversation != "personal":
                await self.store.ensure(access.policy.history)

            if batching:
                if identity.stable:
                    return await self.windows.submit(access, request, payload, send, arrival, position)
                emit("batch", "bypass", reason="unstable_id")
            if not ambient and not replay:
                self.windows.expedite(identity)
            return await self.run(access, request, payload, send, replay=replay)

        except Rejected as exc:
            emit("admission", exc.status, reason=exc.key or exc.status, level="WARNING")
            if ambient:
                return DispatchResult(exc.status, accepted=False, reason=exc.key or exc.status)
            return await self.respond(
                bot,
                event,
                DispatchResult(exc.status, t(exc.key) if exc.key else None),
                send and event.get_type() == "message",
            )
        except (TypeError, ValueError):
            emit("admission", "invalid", reason="invalid_input", level="WARNING")
            return DispatchResult("invalid", accepted=not ambient)
        except SQLAlchemyError:
            emit("failure", "storage", level="ERROR")
            if ambient:
                return DispatchResult("unavailable", accepted=False, reason="storage")
            return await self.respond(
                bot,
                event,
                DispatchResult("unavailable", msg.error.storage()),
                send and event.get_type() == "message",
            )
        except Exception as exc:
            emit("failure", type(exc).__name__, level="ERROR")
            return DispatchResult("unavailable", accepted=not ambient)

    async def run(self, access, request, payload, send, *, replay=None, planned=None, members=()):
        identity = access.identity
        ambient = request.ambient
        bot, event = access.bot, access.event

        async def execute(claim, stop):
            claim.access = access
            claim.members = members
            before = claim.pending
            try:
                return await self._execute(claim, stop, access, request, send)
            finally:
                if not claim.committed:
                    self.prompts.rollback(claim, before)
                if claim.prepared is not None:
                    prepared = claim.prepared
                    claim.prepared = None
                    with suppress(Exception):
                        await prepared.stack.aclose()

        result = await self.scheduler.run(
            identity,
            execute,
            payload=payload,
            replay=replay,
            planned=planned,
            deadline=min(i.start for i in members) + DEADLINE if planned else None,
        )
        if ambient and not result.turn_id:
            return replace(result, message=None, accepted=False)
        if result.status == "timeout" and not result.turn_id and result.message and send:
            return await self.respond(bot, event, result, send)
        return result

    async def _execute(self, claim, stop, access, request, send):
        pending_before = claim.pending
        try:
            async with access.matches:
                result = await self.controller.handle(claim, access, request)
        except StaleTurn:
            raise
        except Rejected as exc:
            emit("execution", exc.status, reason=exc.key, level="WARNING")
            if exc.status in ("denied", "unavailable"):
                claim.pending = None
            result = DispatchResult(exc.status, t(exc.key))
        except ExtensionError:
            emit("failure", "extension_error", level="ERROR")
            result = DispatchResult("extension_error", msg.error.provider())
        except SQLAlchemyError:
            raise
        except Exception as exc:
            emit("failure", type(exc.__cause__ or exc).__name__, level="ERROR")
            result = DispatchResult("failed", msg.error.failed())
        if stop.is_set() or asyncio.current_task().cancelling():
            raise StaleTurn
        if request.ambient and not result.route_id and result.accepted:
            if result.status in {"extension_error", "failed", "unavailable", "timeout", "busy"}:
                result = replace(result, message=None, accepted=False)
            else:
                result = DispatchResult.ignored(f"ambient_{result.status}")
        result = replace(result, turn_id=claim.turn.id)
        new_prompt = claim.pending and (not pending_before or pending_before["token"] != claim.pending["token"])
        if new_prompt and result.status not in {"confirm", "ambiguous", "clarify"}:
            self.prompts.rollback(claim, pending_before)
            new_prompt = False
        elif new_prompt and send:
            claim.pending = {**claim.pending, "ready": False}
        if result.status in ("review", "failed", "denied", "unavailable", "timeout"):
            claim.task = claim.history = None
            claim.clear = False
            if claim.prepared is not None:
                prepared = claim.prepared
                claim.prepared = None
                await prepared.stack.aclose()
        if (
            claim.pending
            and claim.pending.get("actor") == access.source.actor
            and result.status in ("confirm", "ambiguous", "clarify")
        ):
            result = replace(result, token=claim.pending["token"])
        with timed("storage", step="commit", level="DEBUG", turn_id=claim.turn.id) as log:
            await self.store.commit(claim, result)
            log["result"] = "committed"
        if claim.task or claim.clear or claim.forget:
            emit(
                "task",
                "committed",
                turn_id=claim.turn.id,
                route=result.route_id,
                task_id=claim.task.id if claim.task else None,
                status=claim.task.status if claim.task else None,
                clear=claim.clear,
                forget=claim.forget,
            )
        if (claim.pending or {}).get("token") != (pending_before or {}).get("token"):
            emit(
                "prompt",
                "waiting" if claim.pending else "cleared",
                turn_id=claim.turn.id,
                kind=(claim.pending or pending_before).get("kind", "expired"),
            )
        self.prompts.committed(claim, pending_before)
        if claim.prepared is not None:
            for member in claim.members:
                member.started = True
            prepared = claim.prepared
            claim.prepared = None
            self._spawn_handler(prepared)
            return result
        if send and result.message is not None:
            token = claim.pending["token"] if new_prompt and claim.pending else None
            version = claim.pending["version"] if new_prompt and claim.pending else None
            try:
                sent = await self.respond(access.bot, access.event, result, True)
            except BaseException:
                if token is not None:
                    self.prompts.saved.pop((claim.scope, claim.turn.epoch, token), None)
                    with suppress(Exception):
                        await asyncio.shield(self.store.expire_prompt(claim.scope, claim.turn.epoch, token, version))
                raise
            if token is not None:
                if sent.status == "delivery_unknown":
                    self.prompts.saved.pop((claim.scope, claim.turn.epoch, token), None)
                    await self.store.expire_prompt(claim.scope, claim.turn.epoch, token, version)
                else:
                    await self.store.activate_prompt(claim.scope, claim.turn.epoch, token, version)
            return sent
        return result

    async def respond(self, bot, event, result, send):
        if send and result.message is not None:
            with timed("delivery", attempts=1) as log:
                try:
                    await bot.send(event, result.message)
                except Exception as exc:
                    log.update(result="unknown", level="WARNING", error=type(exc).__name__)
                    return replace(result, status="delivery_unknown")
                log["result"] = "sent"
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
    """Submit a trusted native event. Control prompts are sent when send=True; business replies use native send."""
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


async def invalidate_message(bot: Bot, event: Event, *, event_id: str | None = None) -> bool:
    """Withdraw a buffered message using its original author, scene and stable ID."""
    from ..lifecycle import runtime
    from ..storage.batch import withdraw
    from .scope import Source, digest, message_id

    if runtime is None:
        return False
    mid = event_id if event_id is not None else message_id(bot, event)
    if mid is None:
        return False
    source = await Source.resolve(runtime.config.strategy_router_tenant, bot, event, kind="message")
    if not source:
        return False
    key = digest(source.namespace, source.thread, source.actor, "id", mid)
    if not await withdraw(runtime.store, key):
        return False
    if entry := runtime.windows.pending.get(key):
        await runtime.windows.drop([entry], "withdrawn")
    emit("batch", "withdrawn", turn_id=key)
    return True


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


async def cancel_pending(bot: Bot, event: Event):
    """Cancel pending un-dispatched routing turns, buffered batch messages and confirmation prompts."""
    return await _operate(bot, event, "cancel")


async def forget_history(bot: Bot, event: Event, *, token: str | None = None):
    """Erase routing history and active follow-up pointers for the current conversation."""
    return await _operate(bot, event, "forget", choice=(token, "confirm") if token is not None else None)
