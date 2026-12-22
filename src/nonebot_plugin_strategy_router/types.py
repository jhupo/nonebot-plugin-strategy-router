"""Public, adapter-independent contracts. Native payloads never enter RouteState."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from nonebot.adapters import Event, Message
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class RouteTurn(_FrozenModel):
    """An opt-in excerpt of a single task turn, not a native event."""

    text: str = Field(max_length=384)
    reply: str | None = Field(default=None, max_length=384)


class RouteState(_FrozenModel):
    text: str = Field(max_length=4096)
    attachments: tuple[str, ...] = Field(default=(), max_length=32)
    summary: str = Field(default="", max_length=512)
    status: Literal["active", "completed"] | None = None
    history: tuple[RouteTurn, ...] = Field(default=(), max_length=3)


class RouteCandidate(_FrozenModel):
    description: str
    group: str
    action: Literal["new", "continue"] = "new"
    summary: str = Field(default="", max_length=512)


class RouteRequest(_FrozenModel):
    """Images are ordered (MIME type, bytes) pairs, never part of the JSON projection."""

    state: RouteState
    images: tuple[tuple[str, bytes], ...] = Field(default=(), exclude=True, repr=False)
    candidates: Mapping[str, RouteCandidate] = Field(min_length=1, max_length=32)


class RouteDecision(_FrozenModel):
    model_config = ConfigDict(revalidate_instances="always")
    status: Literal["matched", "ambiguous", "no_match"]
    key: str | None
    alternatives: list[str]

    @model_validator(mode="after")
    def check(self):
        if (self.status == "matched") != (self.key is not None) or self.key == "":
            raise ValueError("Only matched decisions require a nonempty key")
        if self.alternatives and (
            self.status != "ambiguous"
            or not 2 <= len(self.alternatives) <= 5
            or len(set(self.alternatives)) != len(self.alternatives)
        ):
            raise ValueError("Invalid ambiguity candidates")
        return self

    def validate_key(self, options: Mapping[str, object]) -> None:
        if (self.key is not None and self.key not in options) or set(self.alternatives).difference(options):
            raise ValueError("Unknown candidate key")

    @classmethod
    def matched(cls, key: str):
        return cls(status="matched", key=key, alternatives=[])

    @classmethod
    def ambiguous(cls, alternatives=()):
        return cls(status="ambiguous", key=None, alternatives=list(alternatives))

    @classmethod
    def no_match(cls):
        return cls(status="no_match", key=None, alternatives=[])


EventType = Literal["message", "notice"]
DEFAULT_EVENT_TYPES: frozenset[EventType] = frozenset({"message"})


class RouteSpec(_FrozenModel):
    route_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$", max_length=96)
    description: str = Field(min_length=1, max_length=512)
    version: str = Field(default="1", pattern=r"^[A-Za-z0-9_.-]{1,96}$")
    affinity: Literal["none", "prefer", "sticky"] = "prefer"
    event_types: frozenset[EventType] = DEFAULT_EVENT_TYPES
    accepts: frozenset[str] = frozenset({"text"})
    batch: bool = False
    shareable: bool = False
    context_scope: Literal["none", "task", "local"] = "task"

    @model_validator(mode="after")
    def validate_spec(self):
        if self.batch and ("message" not in self.event_types or self.context_scope == "local"):
            raise ValueError("Batch routes must accept routable messages")
        if self.shareable and self.context_scope != "task":
            raise ValueError("Shared routes require task context")
        if not self.event_types or not self.description.strip() or not self.accepts:
            raise ValueError("Empty route declaration")
        if not all(re.fullmatch(r"[a-zA-Z0-9_.-]+", k) for k in self.accepts):
            raise ValueError("Invalid segment kind")
        return self


@dataclass(frozen=True, slots=True)
class Attachment:
    index: int
    kind: str
    segment: Any = field(repr=False)
    previous: bool = False
    part_index: int = 0


@dataclass(frozen=True, slots=True)
class RouteMessage:
    event: Event = field(repr=False)
    text: str
    attachments: tuple[Attachment, ...]


@dataclass(frozen=True, slots=True)
class RouteContext:
    route_id: str
    task_id: str
    turn_id: str
    history: tuple[dict, ...]
    attachments: tuple[Attachment, ...]
    summary: str = ""
    text: str = ""
    messages: tuple[RouteMessage, ...] = ()
    scene_history: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class DispatchResult:
    status: str
    message: str | Message | None = None
    route_id: str | None = None
    task_id: str | None = None
    turn_id: str = ""
    accepted: bool = True
    token: str | None = field(default=None, repr=False)
    reason: str | None = None

    @classmethod
    def ignored(cls, reason: str) -> "DispatchResult":
        return cls("ignored", accepted=False, reason=reason)
