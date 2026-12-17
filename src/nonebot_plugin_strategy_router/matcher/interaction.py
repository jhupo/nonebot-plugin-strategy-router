from dataclasses import dataclass
from uuid import uuid4

from nonebot.consts import PREFIX_KEY

from ..config import TASK_TTL
from ..errors import Rejected


@dataclass(slots=True)
class Interaction:
    token: str
    state: dict
    remaining: tuple
    expires: float


class Interactions:
    """Only committed suspension points are visible to the next turn."""

    def __init__(self, store):
        self.store = store
        self.saved = {}

    def stage(self, claim, matcher):
        state = {k: v for k, v in matcher.state.items() if k != PREFIX_KEY}
        ttl = min(TASK_TTL, self.store.retention)
        claim.interaction = Interaction(uuid4().hex, state, tuple(matcher.remain_handlers), self.store.now() + ttl)
        return claim.interaction.token

    def available(self, task):
        point = self.saved.get((task.scope, task.id))
        return bool(point and point.token == task.details.get("native") and point.expires > self.store.now())

    def restore(self, task, matcher):
        if not self.available(task):
            raise Rejected("expired", "prompt.unavailable")
        point = self.saved[task.scope, task.id]
        matcher.state.update(point.state)
        matcher.remain_handlers = list(point.remaining)

    def committed(self, claim):
        if claim.forget:
            self.discard(claim.scope)
        elif claim.clear and claim.active and not claim.task:
            self.saved.pop((claim.scope, claim.active.id), None)
        elif claim.task:
            key = (claim.scope, claim.task.id)
            if claim.interaction:
                self.saved[key] = claim.interaction
            elif not claim.task.details.get("native"):
                self.saved.pop(key, None)

    def discard(self, scope=None):
        now = self.store.now()
        for key, point in list(self.saved.items()):
            if key[0] == scope or point.expires <= now:
                self.saved.pop(key, None)
