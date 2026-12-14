"""Read-only task summaries and permission-checked explicit resumption."""

from ..i18n import command_name, msg, t
from ..storage.tasks import delivery_issues, list_tasks
from ..types import TurnResult
from .execution import check


async def status(store, registry, access, action):
    tasks = await list_tasks(store, access.identity.scope, active=action == "status")
    lines = []
    if action == "status":
        blocked, unsent, interrupted = await delivery_issues(store, access.identity.scope)
        if blocked:
            lines.append(msg.warning.unknown(reference=blocked[:12]))
        if unsent:
            lines.append(msg.warning.unsent())
        if interrupted:
            lines.append(t("warning." + interrupted))
    for task in tasks:
        binding = registry.get(task.route)
        if binding and await access.permits(binding.spec):
            lines.append(f"{task.id[:10]} · {task.route} · {t('status.' + task.status)}")
    return TurnResult(action, "\n".join(lines[:30]) or msg.task.none())


async def resume(store, registry, claim, access, key):
    tasks = await list_tasks(store, claim.scope)
    matches = [t for t in tasks if len(key) >= 6 and t.id.startswith(key)]
    if len(matches) != 1:
        return TurnResult("not_found", msg.task.not_found(command=command_name()))
    task = matches[0]
    binding = registry.get(task.route)
    await check(access, binding, task)
    if task.affinity == "none" and not task.details.get("missing"):
        return TurnResult("completed", msg.task.completed())
    task.status = "waiting_input" if task.details.get("missing") else "active"
    task.updated = store.now()
    claim.clear = False
    claim.task = task
    claim.pending = None
    return TurnResult("resumed", msg.task.resumed(route=task.route), task.route, task.id)
