"""Task controls share the same admission, permissions and cancellation fences."""

from ..i18n import command_name, msg, t
from ..storage import queue
from ..storage.tasks import delivery_issues, list_tasks
from ..types import TurnResult
from .confirmations import PendingPrompts
from .execution import check


class TaskService:
    def __init__(self, store, registry, scheduler):
        self.store = store
        self.registry = registry
        self.scheduler = scheduler
        self.prompts = PendingPrompts(store)

    async def immediate(self, access, action, accepted):
        """Reads and cancellation must not wait for a busy conversation."""
        turn = await queue.admit(self.store, access.identity, action)
        if accepted:
            accepted()
        if action != "cancel":
            return await self._status(access, action)
        self.scheduler.interrupt(turn.scope, turn.epoch)
        self.prompts.discard(turn.scope, turn.epoch)
        if turn.status == "idle":
            return TurnResult("idle", msg.task.idle())
        return TurnResult("cancelled", msg.task.cancelled())

    async def _status(self, access, action):
        tasks = await list_tasks(self.store, access.identity.scope, active=action == "status")
        lines = []
        if action == "status":
            blocked, unsent, interrupted = await delivery_issues(self.store, access.identity.scope)
            if blocked:
                lines.append(msg.warning.unknown(reference=blocked[:12]))
            if unsent:
                lines.append(msg.warning.unsent())
            if interrupted:
                lines.append(t("warning." + interrupted))
        for task in tasks:
            binding = self.registry.get(task.route)
            if binding and await access.permits(binding.spec):
                lines.append(f"{task.id[:10]} · {task.route} · {t('status.' + task.status)}")
        return TurnResult(action, "\n".join(lines[:30]) or msg.task.none())

    async def resume(self, claim, access, key):
        tasks = await list_tasks(self.store, claim.scope)
        matches = [t for t in tasks if len(key) >= 6 and t.id.startswith(key)]
        if len(matches) != 1:
            return TurnResult("not_found", msg.task.not_found(command=command_name()))
        task = matches[0]
        binding = self.registry.get(task.route)
        await check(access, binding, task)
        if task.affinity == "none" and not task.details.get("missing"):
            return TurnResult("completed", msg.task.completed())
        task.status = "waiting_input" if task.details.get("missing") else "active"
        task.updated = self.store.now()
        claim.clear = False
        claim.task = task
        claim.pending = None
        return TurnResult("resumed", msg.task.resumed(route=task.route), task.route, task.id)
