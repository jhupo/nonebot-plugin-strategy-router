"""One pending interaction per conversation, with bounded native-message retention."""

from uuid import uuid4

from ..errors import Rejected
from ..events.messages import capture
from ..events.persistence import decode


class PendingPrompts:
    def __init__(self, store):
        self.store = store
        self.config = store.config
        self.saved = {}

    def rollback(self, claim, before):
        """Release only the prompt staged by this turn, not a previous question."""
        if claim.pending and (not before or claim.pending["token"] != before["token"]):
            self.saved.pop((claim.scope, claim.turn.epoch, claim.pending["token"]), None)
            claim.pending = None

    def committed(self, claim, before):
        if before and (not claim.pending or before["token"] != claim.pending["token"]):
            self.saved.pop((claim.scope, claim.turn.epoch, before["token"]), None)
        if claim.forget:
            self.discard(claim.scope, claim.turn.epoch + 1)

    def expire(self):
        now = self.store.now()
        for k, (expiry, _) in list(self.saved.items()):
            if expiry <= now:
                self.saved.pop(k, None)

    def discard(self, scope, epoch):
        for key in list(self.saved):
            if key[0] == scope and key[1] < epoch:
                self.saved.pop(key, None)

    def remember(self, claim, kind, request=None, **details):
        self.expire()
        token = uuid4().hex
        expires = self.store.now() + min(300, self.config.strategy_router_bind_ttl_seconds)
        if request:
            if len(self.saved) >= self.config.strategy_router_queue_size * 4:
                raise Rejected("busy", "prompt.busy")
            self.saved[claim.scope, claim.turn.epoch, token] = (expires, request)
        claim.pending = dict(
            kind=kind,
            provider=self.store.provider_id,
            token=token,
            expires=expires,
            created=self.store.now(),
            task=claim.active.id if claim.active and not (claim.clear or claim.pause) else None,
            version=claim.version + 1,
            payload=claim.turn.payload
            if request and not any(a.previous for a in request.attachments)
            else None,
            **details,
        )

    def original(self, claim, pending, bot):
        if pending.get("provider") != self.store.provider_id:
            raise Rejected("expired", "prompt.changed")
        stored = self.saved.pop((claim.scope, claim.turn.epoch, pending["token"]), None)
        if stored:
            return stored[1]
        data = pending.get("payload")
        if data and self.config.strategy_router_persist_events:
            try:
                return capture(decode(bot, data), target=data["target"])
            except Exception:
                raise Rejected("expired", "prompt.unavailable") from None
        raise Rejected("expired", "prompt.unavailable")
