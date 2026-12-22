"""Control-plane state transitions: commands, confirmation, affinity, then classification."""

from dataclasses import replace
from time import monotonic

from ..config import FOLLOWUP_TTL
from ..errors import Rejected
from ..i18n import msg
from ..runtime.log import emit
from ..types import DispatchResult
from .confirmation import PendingPrompts
from .context import Candidate, expired, previous
from .executor import RouteExecutor, check
from .selector import compatible


class TurnController:
    def __init__(self, routing, prompts: PendingPrompts):
        self.routing = routing
        self.store = routing.store
        self.config = self.store.config
        self.registry = routing.registry
        self.prompts = prompts
        self.executor = RouteExecutor(self.store, self.registry)

    async def handle(self, claim, access, request):
        access.selection_started = monotonic()
        if not await access.recheck():
            claim.pending = None
            raise Rejected("denied", "permission.expired")
        if expired(request.attachments, self.store.now()):
            raise Rejected("expired", "file.expired")
        if request.notice:
            return await self.executor.prepare(
                claim,
                access,
                request,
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
        if active and now - active.updated >= min(self.store.retention, FOLLOWUP_TTL):
            active = None
            claim.clear = True
        if access.policy.shared:
            if active and not (access.policy.direct or request.operation or request.target):
                prior = self.registry.get(active.route)
                if not prior or prior.spec.version != active.revision or not await access.permits(prior):
                    # Hide the old routing pointer for this actor only.
                    active = claim.active = None
            if request.operation == "forget" and not access.identity.admin:
                return DispatchResult("denied", msg.route.denied())
        if request.operation == "forget" and not request.choice:
            self.prompts.remember(claim, "forget")
            return DispatchResult("confirm", msg.prompt.forget())
        if request.target:
            claim.pending = None
            binding = self.registry.get(request.target)
            await check(access, binding, event=request.event)
            return await self.apply(claim, access, request, Candidate(binding), source="explicit")
        pending = claim.pending
        if request.choice and (
            not pending
            or pending.get("token") != request.choice[0]
            or (request.choice[1] != "reject" and (pending.get("kind") == "forget") != (request.operation == "forget"))
        ):
            return DispatchResult("expired", msg.prompt.expired())
        if pending and not pending.get("ready", True):
            if pending["expires"] > now:
                return DispatchResult("held", msg.prompt.early())
            claim.pending = None
            return DispatchResult("expired", msg.prompt.unavailable())
        claim.pending = None
        if pending and not pending.get("expired"):
            return await self.confirm(claim, access, request, active, pending, now)
        return await self.route(claim, access, request, active)

    async def confirm(self, claim, access, request, active, pending, now):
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
            return await self.route(claim, access, request, active)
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
                return DispatchResult("expired", msg.prompt.changed())
        return await self.apply(claim, access, request, selected, source="confirmation")

    async def route(self, claim, access, request, active):
        if access.policy.direct:
            binding = self.registry.get(next(iter(access.policy.routes)))
            if not binding:
                raise Rejected("unavailable", "route.unavailable")
            return await self.apply(claim, access, request, Candidate(binding), source="direct")
        if active:
            binding = self.registry.get(active.route)
            if not access.policy.shared:
                await check(access, binding, active)
            if request.ambient:
                if binding and binding.spec.context_scope == "local":
                    return DispatchResult.ignored("ambient_local_task")
                return await self.classify(claim, access, request, active)
            if binding and (active.affinity == "sticky" or binding.spec.context_scope == "local"):
                if request.text:
                    return await self.apply(claim, access, request, Candidate(binding, active))
                if not compatible(binding, request):
                    return DispatchResult("incompatible", msg.file.incompatible())
                self.prompts.remember(claim, "files", request)
                return DispatchResult("clarify", msg.file.clarify())
        return await self.classify(claim, access, request, active)

    async def classify(self, claim, access, request, active):
        bindings = {b.spec.route_id: b async for b in self.routing.eligible(access, request)}
        if not bindings:
            emit("candidates", "filtered", routes=[], count=0)
            if request.ambient:
                return DispatchResult.ignored("ambient_no_candidates")
            if not request.text:
                return DispatchResult("incompatible", msg.file.unsupported())
            return DispatchResult("no_match", msg.route.no_match())
        if request.ambient and not request.text and not self.routing.uses_images(request) and not request.selection:
            return DispatchResult.ignored("ambient_unverified_attachment")
        if not request.text and not request.ambient and not self.routing.uses_images(request):
            self.prompts.remember(claim, "files", request)
            return DispatchResult("clarify", msg.file.clarify())
        if selected := request.selection:
            binding = selected.binding
            if bindings.get(binding.spec.route_id) is not binding:
                return DispatchResult.ignored("stale_plan")
            if selected.task:
                if (
                    not active
                    or active.id != selected.task.id
                    or active.details.get("seq") != selected.task.details.get("seq")
                    or not access.owns(active)
                ):
                    return DispatchResult.ignored("stale_plan")
                selected = Candidate(binding, active)
            return await self.apply(claim, access, request, selected, source="batch")
        decision, candidates = await self.routing.resolve(claim, access, request, active, bindings)
        if decision.status == "no_match":
            return DispatchResult("no_match", msg.route.no_match())
        if decision.status == "ambiguous":
            return await self.clarify(claim, access, request, [candidates[k] for k in decision.alternatives])
        selected = candidates[decision.key]
        return await self.apply(claim, access, request, selected, source="extension")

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
            labels.append(f"{i}. {label} {candidate.binding.spec.route_id}")
        self.prompts.remember(claim, "ambiguity", request, choices=choices)
        return DispatchResult("ambiguous", msg.prompt.choose() + "\n" + "\n".join(labels))

    async def apply(self, claim, access, request, selected, *, source="continuation"):
        task = selected.task
        if task and self.store.now() - task.updated >= min(self.store.retention, FOLLOWUP_TTL):
            return DispatchResult("expired", msg.prompt.changed())
        return await self.executor.prepare(claim, access, request, selected, source=source)
