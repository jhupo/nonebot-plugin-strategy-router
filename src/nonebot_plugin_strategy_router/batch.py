"""Public batch protocol. Native events stay on the router side of this boundary."""

from collections.abc import Mapping

from pydantic import ConfigDict, Field

from .types import RouteCandidate, RouteTurn, _FrozenModel


class BatchAttachment(_FrozenModel):
    id: str
    kind: str


class BatchMessage(_FrozenModel):
    id: str
    actor: str
    offset_ms: int
    text: str
    attachments: tuple[BatchAttachment, ...]
    options: tuple[str, ...]
    reply_to: str | None = None
    reply_to_candidate: str | None = None
    media_group: str | None = None


class BatchCandidate(RouteCandidate):
    actor: str
    batch: bool
    status: str | None = None
    history: tuple[RouteTurn, ...] = Field(default=(), max_length=3)


class BatchRequest(_FrozenModel):
    messages: tuple[BatchMessage, ...] = Field(min_length=1, max_length=20)
    candidates: Mapping[str, BatchCandidate] = Field(min_length=1, max_length=32)
    images: tuple[tuple[str, str, bytes], ...] = Field(default=(), exclude=True, repr=False)


class BatchSelection(_FrozenModel):
    model_config = ConfigDict(revalidate_instances="always")
    messages: list[str] = Field(min_length=1)
    anchor: str
    key: str


class BatchDecision(_FrozenModel):
    model_config = ConfigDict(revalidate_instances="always")
    selections: list[BatchSelection]
    deferred: list[str]
    ignored: list[str]

    def validate_partition(self, request: BatchRequest) -> None:
        messages = {m.id: m for m in request.messages}
        ids = self.deferred + self.ignored + [mid for s in self.selections for mid in s.messages]
        if len(ids) != len(messages) or set(ids) != messages.keys():
            raise ValueError("Expected a complete disjoint partition")
        albums = {}
        for index, ids in enumerate([self.deferred, self.ignored, *(s.messages for s in self.selections)]):
            for mid in ids:
                message = messages[mid]
                if message.media_group and albums.setdefault((message.actor, message.media_group), index) != index:
                    raise ValueError("Split media group")
        for s in self.selections:
            option = request.candidates.get(s.key)
            if not option or s.anchor not in s.messages or (len(s.messages) > 1 and not option.batch):
                raise ValueError("Invalid batch selection")
            for mid in s.messages:
                m = messages[mid]
                if m.actor != option.actor or s.key not in m.options:
                    raise ValueError("Candidate outside message permissions")
