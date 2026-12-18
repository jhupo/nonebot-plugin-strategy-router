"""Read-only input and command detection shared by all entry points."""

from dataclasses import dataclass, field, replace

from nonebot.adapters import Bot, Event
from nonebot.consts import PREFIX_KEY
from nonebot.rule import TrieRule
from nonebot.typing import T_State
from nonebot_plugin_alconna.uniseg import At, Image, Reply, SerializeFailed, UniMessage, Voice

from ..matcher import RouteMatcher
from ..storage.models import Task
from ..storage.tasks import history
from ..types import Attachment, RouteCandidate, RouteState, RouteTurn


@dataclass(frozen=True, slots=True)
class Input:
    event: Event
    text: str
    attachments: tuple[Attachment, ...]
    images: tuple[Image | None, ...] = field(default=(), repr=False)
    operation: str = ""
    choice: tuple[str, str | int] | None = None
    target: str | None = None
    notice: bool = False
    ambient: bool = False
    state: T_State = field(default_factory=dict, repr=False, compare=False)

    def ensure_prefix(self, bot: Bot) -> None:
        """Host dispatch and restored prompts may bypass NoneBot's handle_event()."""
        if PREFIX_KEY not in self.state and (self.notice or self.event.get_message()):
            TrieRule.get_value(bot, self.event, self.state)


def capture(event, *, bot, target=None, state=None):
    state = dict(state or {})
    if event.get_type() == "notice":
        if not target:
            raise ValueError("Notices need an explicit route")
        return Input(event, "", (), target=target, notice=True, state=state)
    if event.get_type() != "message":
        raise ValueError("Unsupported event")
    message = event.get_message()
    text = event.get_plaintext().strip()
    refs, images = inspect_segments(message, bot)
    return Input(event, text, refs, images=images, target=target, state=state)


def inspect_segments(message, bot):
    refs = []
    images = []
    for index, segment in enumerate(message):
        if segment.is_text():
            continue
        try:
            view = UniMessage.of(type(message)(segment), bot=bot)
        except (SerializeFailed, NotImplementedError, KeyError, ValueError):
            # Partial platform segments can lack fields required by a UniSeg builder.
            view = ()
        if not view:
            refs.append(Attachment(index, segment.type, segment))
            if segment.type == "image":
                images.append(None)
        for item in view:
            if isinstance(item, (At, Reply)):
                continue
            kind = "audio" if isinstance(item, Voice) else item.type
            if kind in ("other", "text"):
                kind = segment.type
            if kind == "image":
                images.append(item if isinstance(item, Image) else None)
            refs.append(Attachment(index, kind, segment))
    return tuple(refs), tuple(images)


def expired(refs, now):
    for ref in refs:
        timestamp = ref.segment.data.get("expires_at")
        if timestamp is not None:
            try:
                if not float(timestamp) > now:
                    return True
            except (TypeError, ValueError):
                return True
    return False


def previous(refs):
    return tuple(replace(r, previous=True) for r in refs)


ATTACHMENT_KINDS = frozenset({"image", "file", "audio", "video"})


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
        return (spec.route_id, spec.version, self.task.id if self.task else None)

    def option(self, group="g1", *, shared=False):
        spec = self.binding.spec
        details = self.task.details if self.action == "resume" and not shared else {}
        return RouteCandidate(
            description=spec.description,
            group=group,
            action=self.action,
            summary=details.get("summary", "")[:512],
            question=details.get("question", "")[:256],
            expected=expected(self.task) if details else (),
            waiting_input=bool(details.get("missing")),
        )


async def project(store, request, current: Candidate | None, *, shared=False):
    task = current.task if current else None
    details = {}
    turns: tuple[RouteTurn, ...] = ()
    needs: tuple[str, ...] = ()
    if (
        not shared
        and current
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
