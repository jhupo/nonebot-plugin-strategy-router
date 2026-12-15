"""Local state transitions: commands, confirmation, affinity, then classification."""

from dataclasses import replace

from ..errors import Rejected
from ..events.attachments import expired, previous
from ..i18n import command_name, msg, words
from ..types import TurnResult
from .context import Candidate, expected, version
from .execution import RouteExecutor, check
from .selection import compatible
from .tasks import TaskService

YES = words("yes")
NO = words("no")
CONTINUE = words("continue")


class TurnController:
    def __init__(self, routing, tasks: TaskService):
        self.routing = routing
        self.store = routing.store
        self.config = self.store.config
        self.registry = routing.registry
        self.tasks = tasks
        self.prompts = tasks.prompts
        self.executor = RouteExecutor(self.store, routing.metrics, self.prompts)

    async def handle(self, claim, access, request, stop):
        if not await access.recheck():
            claim.pending = None
            raise Rejected("denied", "permission.expired")
        if expired(request.attachments, self.store.now()):
            raise Rejected("expired", "file.expired")
        if request.notice:
            return await self.executor.execute(
                claim,
                access,
                request,
                stop,
                self.registry.get(request.target),
                None,
            )
        now = self.store.now()
        active = claim.active
        if active:
            age = now - active.updated
            if active.status == "completed" and age >= self.config.strategy_router_followup_seconds:
                active = None
                claim.clear = True
            elif active.status != "completed" and age >= self.config.strategy_router_bind_ttl_seconds:
                active = None
                claim.pause = True
                if not request.command and request.text.casefold() in CONTINUE:
                    return TurnResult("suspended", msg.task.suspended(command=command_name()))
        command = request.command
        if command == "new":
            claim.pending = None
            claim.pause = True
            return TurnResult("ready", msg.command.new())
        if command == "resume":
            return await self.tasks.resume(claim, access, request.text)
        if command == "forget":
            if request.text:
                pending = claim.pending
                if not pending or pending.get("kind") != "forget":
                    return TurnResult("invalid", msg.prompt.expired())
                claim.pending = None
                return await self.confirm(claim, access, request, stop, active, pending, now)
            self.prompts.remember(claim, "forget")
            if self.config.strategy_router_entry == "command":
                return TurnResult("confirm", msg.prompt.forget_command(command=command_name()))
            return TurnResult("confirm", msg.prompt.forget())
        if command:
            return TurnResult("invalid", msg.plugin.usage(command=command_name()))
        if request.target:
            claim.pending = None
            return await self.executor.execute(
                claim,
                access,
                request,
                stop,
                self.registry.get(request.target),
                active if active and active.route == request.target else None,
            )
        pending = claim.pending
        claim.pending = None
        if pending and pending.get("expired") and request.text.casefold() not in YES | NO | {"1", "2", "3", "4", "5"}:
            pending = None
        if pending:
            return await self.confirm(claim, access, request, stop, active, pending, now)
        return await self.route(claim, access, request, stop, active)

    async def confirm(self, claim, access, request, stop, active, pending, now):
        """Consume one scoped, versioned prompt; never classify the confirmation word."""
        if pending.get("expired"):
            return TurnResult("expired", msg.prompt.expired())
        if pending["kind"] != "files" and claim.turn.created < pending["created"] and pending["expires"] > now:
            claim.pending = {**pending, "version": claim.version + 1}
            return TurnResult("confirm", msg.prompt.early())
        if (
            pending["expires"] <= now
            or pending["version"] != claim.version
            or not pending.get("ready", True)
            or pending["task"] != (active.id if active else None)
        ):
            return TurnResult("expired", msg.prompt.expired())
        kind = pending["kind"]
        answer = request.text.casefold()
        if kind == "files":
            old = self.prompts.original(claim, pending, access.bot)
            if expired(old.attachments, now):
                return TurnResult("expired", msg.file.expired())
            if not request.text:
                return TurnResult("expired", msg.file.resend())
            request = replace(
                request,
                attachments=previous(old.attachments) + request.attachments,
            )
            return await self.route(claim, access, request, stop, active)
        if answer in NO and not request.attachments:
            return TurnResult("declined", msg.prompt.declined())
        accepted = answer in YES if kind != "ambiguity" else answer in pending["choices"]
        if not accepted or request.attachments:
            claim.pending = {**pending, "version": claim.version + 1}
            return TurnResult("confirm", msg.prompt.retry())
        if kind == "forget":
            claim.forget = True
            return TurnResult("forgotten", msg.task.forgotten())
        if active:
            await check(access, self.registry.get(active.route), active)
        request = self.prompts.original(claim, pending, access.bot)
        if expired(request.attachments, now):
            return TurnResult("expired", msg.file.expired())
        claim.turn.payload = pending.get("payload")
        if kind == "reroute":
            return await self.classify(claim, access, request, stop, None, fresh=True)
        key = pending["choices"][answer] if kind == "ambiguity" else pending["choice"]
        route, rev, task_id = key
        binding = self.registry.get(route)
        if not binding or version(binding.spec) != rev or isinstance(task_id, bool):
            return TurnResult("expired", msg.prompt.changed())
        selected = Candidate(binding)
        if task_id:
            if active and active.id == task_id and active.route == route:
                selected = Candidate(binding, active)
            else:
                paused = await self.routing.resumable(claim, {route: binding})
                selected = next((c for c in paused if c.task.id == task_id), None)
                if not selected:
                    return TurnResult("expired", msg.prompt.changed())
        return await self.apply(claim, access, request, stop, selected, confirmed=True)

    async def route(self, claim, access, request, stop, active):
        if active:
            binding = self.registry.get(active.route)
            await check(access, binding, active)
            locked = active.affinity == "sticky" or binding.spec.context_scope == "local"
            if active.status == "waiting_input" and (locked or not request.text and expected(active)):
                return await self.apply(claim, access, request, stop, Candidate(binding, active))
            if active.status == "active" and locked:
                if request.text:
                    return await self.apply(claim, access, request, stop, Candidate(binding, active))
                if not compatible(binding, request):
                    return TurnResult("incompatible", msg.file.incompatible())
                self.prompts.remember(claim, "files", request)
                return TurnResult("clarify", msg.file.clarify())
        if not request.text:
            bindings = {b.spec.route_id: b async for b in self.routing.eligible(access, request)}
            if not bindings:
                return TurnResult("incompatible", msg.file.unsupported())
            kinds = {a.kind for a in request.attachments}
            paused = await self.routing.resumable(claim, bindings)
            matches = [c for c in paused if kinds.intersection(expected(c.task))]
            if len(matches) == 1:
                return await self.apply(claim, access, request, stop, matches[0])
            if matches:
                return await self.clarify(claim, access, request, matches)
            self.prompts.remember(claim, "files", request)
            return TurnResult("clarify", msg.file.clarify())
        return await self.classify(claim, access, request, stop, active)

    async def classify(self, claim, access, request, stop, active, *, fresh=False):
        decision, candidates = await self.routing.decide(claim, access, request, active, fresh=fresh)
        if decision.status == "no_match":
            return TurnResult("no_match", msg.route.no_match())
        if decision.status == "ambiguous":
            return await self.clarify(claim, access, request, list(candidates.values()))
        selected = candidates[decision.key]
        if selected.action == "resume":
            # Different private IDs may have identical public descriptions.
            option = selected.option()
            same = [c for c in candidates.values() if c.option() == option]
            if len(same) > 1:
                return await self.clarify(claim, access, request, same)
        return await self.apply(claim, access, request, stop, selected, confirmed=fresh)

    async def clarify(self, claim, access, request, candidates):
        if not 2 <= len(candidates) <= 5:
            return TurnResult("ambiguous", msg.route.ambiguous())
        choices = {}
        labels = []
        for i, candidate in enumerate(candidates, 1):
            await check(access, candidate.binding, candidate.task, event=request.event)
            choices[str(i)] = candidate.reference
            label = msg.prompt.create() if not candidate.task else msg.prompt.continue_()
            name = candidate.binding.spec.route_id
            if candidate.action == "resume":
                name += f" ({candidate.task.id[:10]})"
            labels.append(f"{i}. {label} {name}")
        self.prompts.remember(claim, "ambiguity", request, choices=choices)
        return TurnResult("ambiguous", msg.prompt.choose() + "\n" + "\n".join(labels))

    async def apply(self, claim, access, request, stop, selected, *, confirmed=False):
        task, binding = selected.task, selected.binding
        if task and self.store.now() - task.updated >= min(
            self.store.retention,
            (
                self.config.strategy_router_followup_seconds
                if task.status == "completed"
                else self.config.strategy_router_bind_ttl_seconds
            ),
        ):
            return TurnResult("expired", msg.prompt.changed())
        if (
            not confirmed
            and self.config.strategy_router_confirm_switch
            and selected.action != "continue"
            and claim.active
            and not claim.pause
            and claim.active.status != "completed"
        ):
            await check(access, binding, task, event=request.event)
            self.prompts.remember(claim, "switch", request, choice=selected.reference)
            return TurnResult("confirm", msg.prompt.switch(route=binding.spec.route_id))
        self.routing.metrics.record("selection", selected.action, turn=claim.turn.id)
        return await self.executor.execute(claim, access, request, stop, binding, task, rerouted=confirmed)
