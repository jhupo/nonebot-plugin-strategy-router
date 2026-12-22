from nonebot_plugin_orm import Model
from sqlalchemy import JSON, Float, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column


class Conversation(Model):
    __tablename__ = "router_conversation"
    scope: Mapped[str] = mapped_column(String(64), primary_key=True)
    serial: Mapped[int] = mapped_column(default=0)
    epoch: Mapped[int] = mapped_column(default=0)
    version: Mapped[int] = mapped_column(default=0)
    active: Mapped[str | None] = mapped_column(String(32))
    pending: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    lease: Mapped[str | None] = mapped_column(String(32))
    expires: Mapped[float] = mapped_column(Float(53), default=0)


class Task(Model):
    __tablename__ = "router_task"
    __table_args__ = (Index("ix_router_task_scope_time", "scope", "updated"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64))
    route: Mapped[str] = mapped_column(String(96))
    revision: Mapped[str] = mapped_column(String(96))
    affinity: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(24))
    updated: Mapped[float] = mapped_column(Float(53))
    details: Mapped[dict] = mapped_column(JSON)


class Turn(Model):
    __tablename__ = "router_turn"
    __table_args__ = (
        UniqueConstraint("scope", "seq"),
        Index("ix_router_turn_batch", "batch_id", "batch_pos"),
        Index("ix_router_turn_queue", "scope", "status", "seq"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int]
    epoch: Mapped[int]
    status: Mapped[str] = mapped_column(String(32))
    created: Mapped[float] = mapped_column(Float(53), index=True)
    task_id: Mapped[str | None] = mapped_column(String(32))
    route: Mapped[str | None] = mapped_column(String(96))
    actor: Mapped[str | None] = mapped_column(String(64))
    policy: Mapped[str | None] = mapped_column(String(64))
    batch_id: Mapped[str | None] = mapped_column(String(32))
    leader_id: Mapped[str | None] = mapped_column(String(64), index=True)
    batch_pos: Mapped[int | None]
    provider: Mapped[str | None] = mapped_column(String(256))
    payload: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))


class History(Model):
    __tablename__ = "router_history"
    task_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(64), index=True)
    created: Mapped[float] = mapped_column(Float(53))
    content: Mapped[dict] = mapped_column(JSON)


class Outbox(Model):
    __tablename__ = "router_outbox"
    __table_args__ = (UniqueConstraint("scope", "seq"),)
    turn_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(64))
    seq: Mapped[int]
    epoch: Mapped[int]
    status: Mapped[str] = mapped_column(String(16))
    created: Mapped[float] = mapped_column(Float(53))
    text: Mapped[str | None] = mapped_column(Text)
    target: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    receipt: Mapped[str | None] = mapped_column(String(128))


class RouteGroup(Model):
    __tablename__ = "router_group"
    namespace: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    routes: Mapped[list[str]] = mapped_column(JSON)
    mode: Mapped[str] = mapped_column(String(8))
    revision: Mapped[str] = mapped_column(String(32))


class RouteBinding(Model):
    __tablename__ = "router_binding"
    namespace: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    groups: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    conversation: Mapped[str] = mapped_column(String(12))
    batch: Mapped[str] = mapped_column(String(8), default="off", server_default="off")
    trigger: Mapped[str] = mapped_column(String(8))
    generation: Mapped[str] = mapped_column(String(32))
    revision: Mapped[str] = mapped_column(String(32))


class Batch(Model):
    __tablename__ = "router_batch"
    __table_args__ = (Index("ix_router_batch_expiry", "status", "expires"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    bucket: Mapped[str] = mapped_column(String(64))
    token: Mapped[str] = mapped_column(String(32))
    expires: Mapped[float] = mapped_column(Float(53))
    sealed: Mapped[float] = mapped_column(Float(53))
    status: Mapped[str] = mapped_column(String(16))
    plan: Mapped[list] = mapped_column(JSON)
