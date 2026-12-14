"""Local state transitions: commands, confirmation, affinity, then classification."""

from dataclasses import replace

from ..errors import Rejected
from ..events.attachments import expired, previous
from ..i18n import command_name, msg, words
from ..types import TurnResult
from .execution import RouteExecutor, check
from .selection import compatible, version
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
            elif (
                active.status != "completed" and age >= self.config.strategy_router_bind_ttl_seconds
            ):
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
        if (
            pending
            and pending.get("expired")
            and request.text.casefold() not in YES | NO | {"1", "2"}
        ):
            pending = None
        if pending:
            return await self.confirm(claim, access, request, stop, active, pending, now)
        return await self.route(claim, access, request, stop, active)

    async def confirm(self, claim, access, request, stop, active, pending, now):
        """Consume one scoped, versioned prompt; never classify the confirmation word."""
        if pending.get("expired"):
            return TurnResult("expired", msg.prompt.expired())
        if (
            pending["kind"] != "files"
            and claim.turn.created < pending["created"]
            and pending["expires"] > now
        ):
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
            return await self.route(claim, access, request, stop, None)
        key = pending["choices"][answer] if kind == "ambiguity" else pending["choice"]
        route, rev, continuing = key
        binding = self.registry.get(route)
        if not binding or version(binding.spec) != rev:
            return TurnResult("expired", msg.prompt.changed())
        return await self.executor.execute(
            claim,
            access,
            request,
            stop,
            binding,
            active if continuing else None,
            rerouted=True,
        )

    async def route(self, claim, access, request, stop, active):
        if not request.text and not request.attachments:
            return TurnResult("empty", msg.command.empty(command=command_name()))
        if active:
            binding = self.registry.get(active.route)
            await check(access, binding, active)
            if active.status == "waiting_input":
                expected = set(active.details.get("missing", ())) & {
                    "image",
                    "file",
                    "audio",
                    "video",
                }
                if expected and not expected.intersection(a.kind for a in request.attachments):
                    return TurnResult("need_input", msg.file.missing(), active.route, active.id)
            if active.status == "waiting_input" or (
                active.status == "active" and active.affinity == "sticky" and request.text
            ):
                return await self.executor.execute(claim, access, request, stop, binding, active)
        if not request.text and request.attachments:
            if active and active.affinity == "sticky" and active.status == "active":
                if not compatible(binding, request):
                    return TurnResult("incompatible", msg.file.incompatible())
            elif not await anext(self.routing.eligible(access, request), None):
                return TurnResult("incompatible", msg.file.unsupported())
            self.prompts.remember(claim, "files", request)
            return TurnResult("clarify", msg.file.clarify())
        return await self.classify(claim, access, request, stop, active)

    async def classify(self, claim, access, request, stop, active):
        decision, candidates = await self.routing.decide(claim, access, request, active)
        if decision.status == "no_match":
            return TurnResult("no_match", msg.route.no_match())
        if decision.status == "ambiguous":
            if len(candidates) != 2:
                return TurnResult("ambiguous", msg.route.ambiguous())
            choices = {}
            labels = []
            for i, (binding, cont) in enumerate(candidates.values(), 1):
                await check(access, binding)
                choices[str(i)] = (binding.spec.route_id, version(binding.spec), cont)
                label = msg.prompt.continue_() if cont else msg.prompt.create()
                labels.append(f"{i}. {label} {binding.spec.route_id}")
            self.prompts.remember(claim, "ambiguity", request, choices=choices)
            return TurnResult("ambiguous", msg.prompt.choose() + "\n" + "\n".join(labels))
        binding, continuing = candidates[decision.key]
        if active and active.status == "active" and not continuing:
            await check(access, binding)
            self.prompts.remember(
                claim,
                "switch",
                request,
                choice=(binding.spec.route_id, version(binding.spec), False),
            )
            return TurnResult("confirm", msg.prompt.switch(route=binding.spec.route_id))
        return await self.executor.execute(
            claim,
            access,
            request,
            stop,
            binding,
            active if continuing else None,
        )
