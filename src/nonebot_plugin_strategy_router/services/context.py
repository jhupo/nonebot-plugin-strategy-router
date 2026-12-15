"""Local candidate identity and the bounded, provider-visible task projection."""

from dataclasses import dataclass

from ..matcher import RouteMatcher
from ..storage.models import Task
from ..storage.tasks import history
from ..types import RouteOption, RouteState, RouteTurn

ATTACHMENT_KINDS = frozenset({"image", "file", "audio", "video"})


def version(spec):
    return f"{spec.revision}:{spec.resume_version}"


def expected(task):
    if not task:
        return ()
    return tuple(sorted(ATTACHMENT_KINDS.intersection(task.details.get("missing", ()))))


@dataclass(frozen=True, slots=True)
class Candidate:
    binding: type[RouteMatcher]
    task: Task | None = None

    @property
    def action(self):
        if self.task is None:
            return "new"
        return "resume" if self.task.status == "suspended" else "continue"

    @property
    def reference(self):
        spec = self.binding.spec
        return (spec.route_id, version(spec), self.task.id if self.task else None)

    def option(self):
        spec = self.binding.spec
        details = self.task.details if self.action == "resume" else {}
        return RouteOption(
            description=spec.description,
            when_to_use=spec.when_to_use,
            when_not_to_use=spec.when_not_to_use,
            action=self.action,
            summary=details.get("summary", "")[:512],
            question=details.get("question", "")[:256],
            expected=expected(self.task) if details else (),
            waiting_input=bool(details.get("missing")),
        )


async def project(store, request, current: Candidate | None):
    task = current.task if current else None
    details = {}
    turns: tuple[RouteTurn, ...] = ()
    needs: tuple[str, ...] = ()
    if (
        current
        and task
        and current.binding.spec.context_scope == "task"
        and task.details.get("context_scope") == "task"
        and task.details.get("provider") == store.provider_id
    ):
        details = task.details
        needs = expected(task)
        if limit := store.config.strategy_router_history_turns:
            rows = await history(store, task, limit=limit, outbound=True)
            turns = tuple(
                RouteTurn(text=row["text"][:384], reply=(row.get("reply") or "")[:384] or None) for row in rows
            )
    return RouteState.model_validate(
        {
            "text": request.text,
            "attachments": tuple(a.kind for a in request.attachments),
            "status": task.status if task else None,
            "history": turns,
            "expected": needs,
            "summary": details.get("summary", "")[:512],
            "question": details.get("question", "")[:256],
        }
    )
