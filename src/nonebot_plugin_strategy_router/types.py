"""Public, adapter-independent contracts. Native payloads never enter RouteState."""

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from nonebot.adapters import Message
from pydantic import BaseModel, ConfigDict, Field, InstanceOf, PositiveFloat, model_validator


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class RouteTurn(Frozen):
    """An opt-in excerpt of a single task turn, not a native event."""

    text: str = Field(max_length=384)
    reply: str | None = Field(default=None, max_length=384)


class RouteState(Frozen):
    text: str = Field(max_length=4096)
    attachments: tuple[str, ...] = ()
    summary: str = Field(default="", max_length=512)
    question: str = Field(default="", max_length=256)
    status: Literal["active", "waiting_input", "completed"] | None = None
    history: tuple[RouteTurn, ...] = Field(default=(), max_length=3)
    expected: tuple[str, ...] = ()


class RouteOption(Frozen):
    description: str
    when_to_use: str = ""
    when_not_to_use: str = ""
    action: Literal["new", "continue", "resume"] = "new"
    summary: str = Field(default="", max_length=512)
    question: str = Field(default="", max_length=256)
    expected: tuple[str, ...] = ()
    waiting_input: bool = False

    @model_validator(mode="before")
    @classmethod
    def legacy_continuation(cls, values):
        if isinstance(values, dict) and "continuation" in values and "action" not in values:
            values = values.copy()
            flag = values.pop("continuation")
            if not isinstance(flag, bool):
                raise ValueError("Expected a boolean continuation flag")
            values["action"] = "continue" if flag else "new"
        return values

    @property
    def continuation(self) -> bool:
        """Compatibility for Python providers reading the previous flag."""
        return self.action == "continue"


class RouteInput(Frozen):
    """The complete JSON input shared by the two built-in providers."""

    state: RouteState
    options: Mapping[str, RouteOption] = Field(min_length=1, max_length=32)


class RouteDecision(Frozen):
    model_config = ConfigDict(revalidate_instances="always")
    status: Literal["matched", "ambiguous", "no_match"]
    key: str | None

    @model_validator(mode="after")
    def check(self):
        if (self.status == "matched") != (self.key is not None) or self.key == "":
            raise ValueError("Only matched decisions require a nonempty key")
        return self

    def validate_key(self, options: Mapping[str, object]) -> None:
        if self.key is not None and self.key not in options:
            raise ValueError("Unknown candidate key")

    @classmethod
    def matched(cls, key: str):
        return cls(status="matched", key=key)

    @classmethod
    def ambiguous(cls):
        return cls(status="ambiguous", key=None)

    @classmethod
    def no_match(cls):
        return cls(status="no_match", key=None)


EventType = Literal["message", "notice"]
DEFAULT_EVENT_TYPES: frozenset[EventType] = frozenset({"message"})


class RouteSpec(Frozen):
    route_id: str = Field(pattern=r"^[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$", max_length=96)
    description: str = Field(min_length=1, max_length=512)
    permission_node: str = Field(pattern=r"^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$")
    revision: str = Field(default="1", pattern=r"^[A-Za-z0-9_.-]{1,45}$")
    resume_version: str = Field(default="1", pattern=r"^[A-Za-z0-9_.-]{1,45}$")
    when_to_use: str = Field(default="", max_length=512)
    when_not_to_use: str = Field(default="", max_length=512)
    affinity: Literal["none", "prefer", "sticky"] = "prefer"
    event_types: frozenset[EventType] = DEFAULT_EVENT_TYPES
    accepts: frozenset[str] = frozenset({"text"})
    private_only: bool = False
    max_bytes: int | None = Field(default=None, gt=0)
    formats: frozenset[str] = frozenset()
    effect: Literal["read", "write"] = "read"
    context_scope: Literal["none", "task", "local"] = "task"
    timeout: PositiveFloat = 60
    requires: tuple[str, ...] = ()
    input_schema: type[BaseModel] | None = None
    result_schema: type[BaseModel] | None = None

    @model_validator(mode="after")
    def validate_spec(self):
        if not self.event_types or not self.description.strip() or not self.accepts:
            raise ValueError("Empty route declaration")
        if not all(re.fullmatch(r"[a-zA-Z0-9_.-]+", k) for k in self.accepts):
            raise ValueError("Invalid segment kind")
        if any(not name.strip() for name in (*self.formats, *self.requires)):
            raise ValueError("Formats and module names must not be blank")
        if self.effect == "write":
            raise ValueError("Write operations are disabled in this release")
        return self


@dataclass(frozen=True, slots=True)
class Attachment:
    index: int
    kind: str
    segment: Any = field(repr=False)
    previous: bool = False


@dataclass(frozen=True, slots=True)
class RouteContext:
    route_id: str
    task_id: str
    turn_id: str
    history: tuple[dict, ...]
    missing: tuple[str, ...]
    attachments: tuple[Attachment, ...]
    cancelled: InstanceOf[asyncio.Event]
    resume_ref: str | None = None
    summary: str = ""
    text: str = ""
    input_schema: type[BaseModel] | None = None

    def validate_input(self, data: Any) -> Any:
        """Validate handler-parsed fields without rewriting the native message."""
        return self.input_schema.model_validate(data) if self.input_schema else data


@dataclass(frozen=True, slots=True)
class RouteResult:
    display_text: str | Message | None = None
    status: Literal["done", "working", "need_input", "out_of_scope", "failed"] = "done"
    data: Any = None
    missing: tuple[str, ...] = ()
    summary: str = ""
    resume_ref: str | None = None
    sources: tuple[str, ...] = ()
    question: str = ""

    def __post_init__(self):
        if self.status not in ("done", "working", "need_input", "out_of_scope", "failed"):
            raise ValueError("Invalid handler status")
        if not isinstance(self.missing, tuple) or any(not isinstance(k, str) or not k.strip() for k in self.missing):
            raise TypeError("Expected missing to be a tuple of nonempty field names")
        if self.status == "need_input" and (not self.missing or not self.display_text):
            raise ValueError("need_input requires missing fields and a prompt")
        if self.display_text is not None and not isinstance(self.display_text, (str, Message)):
            raise TypeError("Expected text or native Message")


@dataclass(frozen=True, slots=True)
class TurnResult:
    status: str
    message: str | Message | None = None
    route_id: str | None = None
    task_id: str | None = None
    data: Any = None
    sources: tuple[str, ...] = ()
    turn_id: str = ""
    delivery: Literal["sent", "held", "pending", "unknown", "cancelled"] | None = None
