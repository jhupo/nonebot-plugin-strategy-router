"""A bounded, database-ordered queue. Waiters never hold a global execution slot."""

import asyncio
from contextlib import suppress
from time import monotonic

from ..errors import Rejected, StaleTurn
from ..i18n import msg
from ..storage import queue
from ..storage.store import Claim
from ..types import DispatchResult
from .log import emit


class Scheduler:
    def __init__(self, store) -> None:
        self.store = store
        self.config = store.config
        self.slots = asyncio.Semaphore(self.config.strategy_router_concurrency)
        self.running: dict[tuple[str, int], tuple[Claim, asyncio.Task[DispatchResult], asyncio.Event]] = {}
        self.waiters: set[asyncio.Task] = set()
        self.queues: dict[tuple[str, int], dict[int, asyncio.Event]] = {}
        self.closed = False

    async def _heartbeat(self, claim, worker, stop):
        while not worker.done():
            await asyncio.sleep(min(1, self.store.lease / 3))
            try:
                await self.store.verify(claim, renew=True)
            except Exception as exc:
                emit("lease", "lost", level="WARNING", turn_id=claim.turn.id, error=type(exc).__name__)
                stop.set()
                worker.cancel()
                return

    def interrupt(self, turn):
        for (scope, epoch), (claim, worker, stop) in list(self.running.items()):
            if scope == turn.scope and (
                epoch < turn.epoch or (claim.turn.actor == turn.actor and claim.turn.seq < turn.seq)
            ):
                emit("queue", "interrupted", turn_id=claim.turn.id)
                stop.set()
                worker.cancel()

    async def run(self, identity, execute, *, payload=None, replay=None, planned=None, deadline=None):
        if self.closed or len(self.waiters) >= 9 * self.config.strategy_router_concurrency:
            emit("queue", "closed" if self.closed else "full", level="WARNING", outstanding=len(self.waiters))
            raise Rejected("busy", "error.busy")
        started = monotonic()
        caller = asyncio.current_task()
        self.waiters.add(caller)
        claim = turn = key = None
        held = False
        try:
            turn = planned or replay or await queue.admit(self.store, identity, payload=payload)
            emit("admission", "allowed", turn_id=turn.id, replay=replay is not None)
            key = (turn.scope, turn.epoch)
            local_queue = self.queues.setdefault(key, {})
            if turn.seq in local_queue:
                key = None
                raise StaleTurn
            ready = local_queue[turn.seq] = asyncio.Event()
            emit("queue", "waiting", level="DEBUG", turn_id=turn.id, depth=len(local_queue), running=len(self.running))
            wait = self.config.strategy_router_queue_timeout_seconds
            if deadline is not None:
                wait = min(wait, deadline - asyncio.get_running_loop().time())
                if wait <= 0:
                    raise TimeoutError
            async with asyncio.timeout(wait):
                while not claim:
                    if self.closed:
                        raise StaleTurn
                    # Only the local head competes for a slot. The database still
                    # arbitrates earlier turns admitted on other instances.
                    if min(local_queue) != turn.seq:
                        ready.clear()
                        try:
                            await asyncio.wait_for(ready.wait(), timeout=0.25)
                        except TimeoutError:
                            if not await self.store.valid_epoch(turn):
                                raise StaleTurn from None
                        continue
                    # A cancelled waiting turn must not need a free business slot to exit.
                    try:
                        await asyncio.wait_for(self.slots.acquire(), timeout=0.25)
                    except TimeoutError:
                        if not await self.store.valid_epoch(turn):
                            raise StaleTurn from None
                        continue
                    held = True
                    claim = await queue.claim(self.store, turn, replay=replay is not None)
                    if not claim:
                        held = False
                        self.slots.release()
                        await asyncio.sleep(0.04)
            emit("queue", "acquired", level="DEBUG", turn_id=turn.id, wait_ms=round((monotonic() - started) * 1000, 2))
            stop = asyncio.Event()
            worker = asyncio.create_task(execute(claim, stop))
            beat = asyncio.create_task(self._heartbeat(claim, worker, stop))
            self.running[key] = (claim, worker, stop)
            try:
                async with asyncio.timeout(self.config.strategy_router_turn_timeout_seconds):
                    return await worker
            except asyncio.CancelledError:
                if not stop.is_set() or caller.cancelling():
                    raise
                return DispatchResult("cancelled")
            finally:
                stop.set()
                beat.cancel()
                with suppress(asyncio.CancelledError):
                    await beat
                self.running.pop(key, None)
        except StaleTurn:
            emit("queue", "stale", turn_id=turn.id if turn else None)
            return DispatchResult("cancelled")
        except TimeoutError:
            if turn and not await self.store.valid_epoch(turn):
                return DispatchResult("cancelled")
            emit(
                "scheduler",
                "timeout",
                level="WARNING",
                step="execution" if claim else "queue",
                turn_id=turn.id if turn else None,
            )
            return DispatchResult(
                "timeout",
                msg.error.timeout() if not claim or not claim.committed else None,
            )
        finally:
            try:
                if turn and (not replay or claim):
                    await queue.finish(self.store, turn, claim)
            finally:
                if key is not None:
                    local_queue.pop(turn.seq, None)
                    if local_queue:
                        local_queue[min(local_queue)].set()
                    else:
                        self.queues.pop(key, None)
                self.waiters.discard(caller)
                if held:
                    self.slots.release()

    async def close(self):
        self.closed = True
        if self.waiters:
            _, pending = await asyncio.wait(tuple(self.waiters), timeout=5)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
