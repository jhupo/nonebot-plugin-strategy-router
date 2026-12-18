"""Local state transitions: commands, confirmation, affinity, then classification."""

from dataclasses import replace
from time import monotonic

from ..config import FOLLOWUP_TTL, TASK_TTL
from ..errors import Rejected
from ..i18n import msg
from ..runtime.log import emit
from ..storage.outbox import prompt_status
from ..types import DispatchResult
from .context import Candidate, expected, expired, previous
from .executor import RouteExecutor, check
from .selector import compatible
from .task import TaskService


class TurnController:
    def __init__(self, routing, tasks: TaskService):
        self.routing = routing
        self.store = routing.store
        self.config = self.store.config
        self.registry = routing.registry
        self.tasks = tasks
        self.prompts = tasks.prompts
        self.executor = RouteExecutor(self.store, tasks.interactions, self.prompts, self.registry)

    async def handle(self, claim, access, request, stop):
        access.selection_started = monotonic()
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
                Candidate(self.registry.get(request.target)),
                source="notice",
            )
        now = self.store.now()
        active = claim.active
        actor = access.source.actor
        if claim.pending and not claim.pending.get("expired"):
            if (
                claim.pending["expires"] <= now
                or claim.pending.get("policy") != access.policy.version
                and claim.pending.get("actor") == actor
            ):
                claim.pending = None
                return DispatchResult("expired", msg.prompt.expired())
            if request.ambient:
                return DispatchResult.ignored("ambient_pending_" + claim.pending["kind"])
            if claim.pending.get("actor") != actor:
                return DispatchResult("held", msg.prompt.early())
        if active:
            age = now - active.updated
            if active.status == "completed" and age >= FOLLOWUP_TTL:
                active = None
                claim.clear = True
            elif active.status != "completed" and age >= TASK_TTL:
                active = None
                claim.pause = True
        if request.ambient and active and active.details.get("native"):
            return DispatchResult.ignored("ambient_native_wait")
        if access.policy.shared:
            if (
                active
                and active.status == "completed"
                and not (access.policy.direct or request.operation or request.target)
            ):
                prior = self.registry.get(active.route)
                if not prior or prior.spec.version != active.revision or not await access.permits(prior):
                    # Hide the old task for this actor only. A miss must not clear another member's follow-up.
                    active = claim.active = None
            if request.operation == "forget" and not access.identity.admin:
                return DispatchResult("denied", msg.route.denied())
            if (
                active
                and not access.owns(active)
                and (
                    request.operation == "pause"
                    or (active.status != "completed" and (request.operation == "resume" or request.target))
                )
            ):
                return DispatchResult("denied", msg.route.denied())
            if (
                active
                and active.details.get("native")
                and active.details.get("waiter") != actor
                and request.operation != "forget"
            ):
                return DispatchResult("held", msg.prompt.early())
        if request.operation == "pause":
            claim.pending = None
            claim.pause = True
            return DispatchResult("paused", msg.task.suspended())
        if request.operation == "resume":
            return await self.tasks.resume(claim, access, request.text)
        if request.operation == "forget" and not request.choice:
            self.prompts.remember(claim, "forget")
            return DispatchResult("confirm", msg.prompt.forget())
        if request.target:
            claim.pending = None
            binding = self.registry.get(request.target)
            await check(access, binding, event=request.event)
            return await self.apply(claim, access, request, stop, Candidate(binding), source="explicit")
        pending = claim.pending
        if request.choice and (
            not pending
            or pending.get("token") != request.choice[0]
            or (request.choice[1] != "reject" and (pending.get("kind") == "forget") != (request.operation == "forget"))
        ):
            return DispatchResult("expired", msg.prompt.expired())
        if pending and not pending.get("ready", True):
            if pending["expires"] > now and await prompt_status(self.store, pending.get("prompt")) in (
                "pending",
                "sending",
            ):
                return DispatchResult("held", msg.prompt.early())
            claim.pending = None
            return DispatchResult("expired", msg.prompt.unavailable())
        claim.pending = None
        if pending and not pending.get("expired"):
            return await self.confirm(claim, access, request, stop, active, pending, now)
        if active and (prompt := active.details.get("prompt")):
            status = await prompt_status(self.store, prompt)
            ready = active.details.get("ready_at")
            if status in ("pending", "sending"):
                return DispatchResult("held", msg.prompt.early())
            if status != "sent" or ready is None:
                claim.clear = True
                return DispatchResult("expired", msg.prompt.unavailable())
            if claim.turn.created < ready:
                return DispatchResult("held", msg.prompt.early())
        if active and active.details.get("native") and not self.tasks.interactions.available(active):
            claim.clear = True
            return DispatchResult("expired", msg.prompt.unavailable())
        return await self.route(claim, access, request, stop, active)

    async def confirm(self, claim, access, request, stop, active, pending, now):
        """Consume one scoped, versioned prompt; never classify the confirmation word."""
        if pending["kind"] != "files" and claim.turn.created < pending["created"] and pending["expires"] > now:
            claim.pending = {**pending, "version": claim.version + 1}
            return DispatchResult("confirm", msg.prompt.early())
        if (
            pending["expires"] <= now
            or pending["version"] != claim.version
            or not pending.get("ready", True)
            or pending["task"] != (active.id if active else None)
        ):
            return DispatchResult("expired", msg.prompt.expired())
        kind = pending["kind"]
        answer = str(request.choice[1]) if request.choice else ""
        if kind == "files":
            old = self.prompts.original(claim, pending, access.bot)
            if expired(old.attachments, now):
                return DispatchResult("expired", msg.file.expired())
            if not request.text:
                return DispatchResult("expired", msg.file.resend())
            request = replace(
                request,
                attachments=previous(old.attachments) + request.attachments,
            )
            return await self.route(claim, access, request, stop, active)
        if answer == "reject" and not request.attachments:
            return DispatchResult("declined", msg.prompt.declined())
        accepted = answer == "confirm" if kind != "ambiguity" else answer in pending["choices"]
        if not accepted or request.attachments:
            claim.pending = {**pending, "version": claim.version + 1}
            return DispatchResult("confirm", msg.prompt.retry())
        if kind == "forget":
            claim.forget = True
            return DispatchResult("forgotten", msg.task.forgotten())
        if active:
            await check(access, self.registry.get(active.route), active)
        request = self.prompts.original(claim, pending, access.bot)
        if expired(request.attachments, now):
            return DispatchResult("expired", msg.file.expired())
        claim.turn.payload = pending.get("payload")
        if kind == "reroute":
            return await self.classify(claim, access, request, stop, None, fresh=True)
        key = pending["choices"][answer] if kind == "ambiguity" else pending["choice"]
        route, rev, task_id = key
        binding = self.registry.get(route)
        if not binding or binding.spec.version != rev or isinstance(task_id, bool):
            return DispatchResult("expired", msg.prompt.changed())
        selected = Candidate(binding)
        if task_id:
            if active and active.id == task_id and active.route == route:
                selected = Candidate(binding, active)
            else:
                paused = await self.routing.resumable(claim, {route: binding})
                selected = next((c for c in paused if c.task.id == task_id), None)
                if not selected:
                    return DispatchResult("expired", msg.prompt.changed())
        return await self.apply(claim, access, request, stop, selected, confirmed=True, source="confirmation")

    async def route(self, claim, access, request, stop, active):
        if request.ambient and active and (needs := expected(active)):
            if not set(needs).intersection(a.kind for a in request.attachments):
                return DispatchResult.ignored("ambient_missing_attachment")
            if access.policy.direct:
                return DispatchResult.ignored("ambient_unverified_attachment")
        if access.policy.direct:
            binding = self.registry.get(next(iter(access.policy.routes)))
            if not binding:
                raise Rejected("unavailable", "route.unavailable")
            if active and active.status == "completed":
                active = None
            return await self.apply(claim, access, request, stop, Candidate(binding, active), source="direct")
        if active:
            binding = self.registry.get(active.route)
            if active.status != "completed" or not access.policy.shared:
                await check(access, binding, active)
            if request.ambient:
                if binding.spec.context_scope == "local":
                    return DispatchResult.ignored("ambient_local_task")
                return await self.classify(claim, access, request, stop, active)
            locked = active.affinity == "sticky" or binding.spec.context_scope == "local"
            if active.status == "waiting_input" and locked:
                return await self.apply(claim, access, request, stop, Candidate(binding, active))
            if active.status in ("active", "completed") and (
                locked and (active.status != "completed" or binding.spec.context_scope == "local")
            ):
                if request.text:
                    return await self.apply(claim, access, request, stop, Candidate(binding, active))
                if not compatible(binding, request):
                    return DispatchResult("incompatible", msg.file.incompatible())
                self.prompts.remember(claim, "files", request)
                return DispatchResult("clarify", msg.file.clarify())
        return await self.classify(claim, access, request, stop, active)

    async def classify(self, claim, access, request, stop, active, *, fresh=False):
        bindings = {b.spec.route_id: b async for b in self.routing.eligible(access, request)}
        if not bindings:
            emit("candidates", "filtered", routes=[], count=0)
            if request.ambient:
                return DispatchResult.ignored("ambient_no_candidates")
            if not request.text:
                return DispatchResult("incompatible", msg.file.unsupported())
            return DispatchResult("no_match", msg.route.no_match())
        if request.ambient and not request.text and not self.routing.uses_images(request):
            return DispatchResult.ignored("ambient_unverified_attachment")
        paused = await self.routing.resumable(claim, bindings) if not fresh and claim.turn.seq > 1 else []
        if not request.text and not fresh and not request.ambient:
            kinds = {a.kind for a in request.attachments}
            matches = [c for c in paused if kinds.intersection(expected(c.task))]
            if (
                active
                and active.status == "waiting_input"
                and active.route in bindings
                and kinds.intersection(expected(active))
            ):
                matches.insert(0, Candidate(bindings[active.route], active))
            if matches:
                emit(
                    "candidates",
                    "attachment",
                    routes=sorted({c.binding.spec.route_id for c in matches}),
                    count=len(matches),
                )
            if len(matches) == 1:
                return await self.apply(claim, access, request, stop, matches[0])
            if matches:
                return await self.clarify(claim, access, request, matches)
            if not self.routing.uses_images(request):
                self.prompts.remember(claim, "files", request)
                return DispatchResult("clarify", msg.file.clarify())
        decision, candidates = await self.routing.resolve(claim, access, request, active, bindings, paused)
        if decision.status == "no_match":
            return DispatchResult("no_match", msg.route.no_match())
        if decision.status == "ambiguous":
            return await self.clarify(claim, access, request, [candidates[k] for k in decision.alternatives])
        selected = candidates[decision.key]
        if selected.action == "resume":
            # Different private IDs may have identical public descriptions.
            option = selected.option(shared=access.policy.shared)
            same = [
                c
                for c in candidates.values()
                if c.binding is selected.binding and c.option(shared=access.policy.shared) == option
            ]
            if len(same) > 1:
                return await self.clarify(claim, access, request, same)
        return await self.apply(claim, access, request, stop, selected, confirmed=fresh, source="extension")

    async def clarify(self, claim, access, request, candidates):
        if request.ambient:
            return DispatchResult.ignored("ambient_ambiguous")
        if not 2 <= len(candidates) <= 5:
            return DispatchResult("ambiguous", msg.route.ambiguous())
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
        return DispatchResult("ambiguous", msg.prompt.choose() + "\n" + "\n".join(labels))

    async def apply(self, claim, access, request, stop, selected, *, confirmed=False, source="continuation"):
        task, binding = selected.task, selected.binding
        switching = (
            selected.action != "continue" and claim.active and not claim.pause and claim.active.status != "completed"
        )
        if request.ambient and switching:
            return DispatchResult.ignored("ambient_switch")
        if access.policy.shared:
            if switching and not access.owns(claim.active):
                return DispatchResult("denied", msg.route.denied())
            if selected.action == "resume" and not access.owns(task):
                return DispatchResult("denied", msg.route.denied())
        if task and self.store.now() - task.updated >= min(
            self.store.retention,
            (FOLLOWUP_TTL if task.status == "completed" else TASK_TTL),
        ):
            return DispatchResult("expired", msg.prompt.changed())
        if switching and not confirmed and self.config.strategy_router_confirm_switch:
            await check(access, binding, task, event=request.event)
            self.prompts.remember(claim, "switch", request, choice=selected.reference)
            return DispatchResult("confirm", msg.prompt.switch(route=binding.spec.route_id))
        return await self.executor.execute(claim, access, request, stop, selected, rerouted=confirmed, source=source)
