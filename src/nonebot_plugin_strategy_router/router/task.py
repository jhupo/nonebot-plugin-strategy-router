"""Task controls share the same admission, permissions and cancellation fences."""

from ..i18n import msg
from ..matcher.interaction import Interactions
from ..runtime.log import emit
from ..storage import queue
from ..storage.tasks import list_tasks
from ..types import DispatchResult, TaskInfo
from .confirmation import PendingPrompts
from .executor import check


class TaskService:
    def __init__(self, store, registry, scheduler):
        self.store = store
        self.registry = registry
        self.scheduler = scheduler
        self.prompts = PendingPrompts(store)
        self.interactions = Interactions(store)

    async def cancel(self, access):
        turn = await queue.admit(self.store, access.identity, cancel_current=True, access=access)
        emit("admission", "allowed", turn_id=turn.id, operation="cancel")
        self.scheduler.interrupt(turn.scope, turn.epoch)
        self.prompts.discard(turn.scope, turn.epoch)
        self.interactions.discard(turn.scope)
        if turn.status == "idle":
            return DispatchResult("idle", msg.task.idle())
        return DispatchResult("cancelled", msg.task.cancelled())

    async def visible(self, access, active=False):
        rows = await list_tasks(self.store, access.identity.scope, active=active)
        result = []
        for row in rows:
            binding = self.registry.get(row.route)
            if binding and await access.permits(binding):
                result.append(TaskInfo(row.id, row.route, row.status, row.updated))
        return tuple(result)

    async def resume(self, claim, access, key):
        tasks = await list_tasks(self.store, claim.scope)
        matches = [t for t in tasks if len(key) >= 6 and t.id.startswith(key)]
        if len(matches) != 1:
            return DispatchResult("not_found", msg.task.not_found())
        task = matches[0]
        if not access.owns(task) or (task.details.get("native") and task.details.get("waiter") != access.source.actor):
            return DispatchResult("denied", msg.route.denied())
        binding = self.registry.get(task.route)
        await check(access, binding, task)
        if task.details.get("native") and not self.interactions.available(task):
            return DispatchResult("expired", msg.prompt.unavailable())
        if task.details.get("prompt") and task.details.get("ready_at") is None:
            return DispatchResult("expired", msg.prompt.unavailable())
        if task.status == "completed":
            return DispatchResult("completed", msg.task.completed())
        task.status = "waiting_input" if task.details.get("missing") or task.details.get("native") else "active"
        task.updated = self.store.now()
        claim.clear = False
        claim.task = task
        claim.pending = None
        return DispatchResult("resumed", msg.task.resumed(route=task.route), task.route, task.id)
