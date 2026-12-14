"""Initial tables for the strategy router."""

import sqlalchemy as sa
from alembic import op

revision = "0001_strategy_router"
down_revision = None
branch_labels = ("nonebot_plugin_strategy_router",)
depends_on = None


def upgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    op.create_table(
        "router_conversation",
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("serial", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("active", sa.String(length=32), nullable=True),
        sa.Column("pending", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("lease", sa.String(length=32), nullable=True),
        sa.Column("expires", sa.Float(precision=53), nullable=False),
        sa.PrimaryKeyConstraint("scope", name=op.f("pk_router_conversation")),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_table(
        "router_history",
        sa.Column("task_id", sa.String(length=32), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("created", sa.Float(precision=53), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("task_id", "seq", name=op.f("pk_router_history")),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_index(op.f("ix_router_history_scope"), "router_history", ["scope"], unique=False)
    op.create_table(
        "router_outbox",
        sa.Column("turn_id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created", sa.Float(precision=53), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("target", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("receipt", sa.String(length=128), nullable=True),
        sa.PrimaryKeyConstraint("turn_id", name=op.f("pk_router_outbox")),
        sa.UniqueConstraint("scope", "seq", name=op.f("uq_router_outbox_scope")),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_table(
        "router_task",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("route", sa.String(length=96), nullable=False),
        sa.Column("revision", sa.String(length=96), nullable=False),
        sa.Column("affinity", sa.String(length=12), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("updated", sa.Float(precision=53), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_router_task")),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_index("ix_router_task_scope_time", "router_task", ["scope", "updated"], unique=False)
    op.create_table(
        "router_turn",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created", sa.Float(precision=53), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("route", sa.String(length=96), nullable=True),
        sa.Column("provider", sa.String(length=256), nullable=True),
        sa.Column("payload", sa.JSON(none_as_null=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_router_turn")),
        sa.UniqueConstraint("scope", "seq", name=op.f("uq_router_turn_scope")),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_index(op.f("ix_router_turn_created"), "router_turn", ["created"], unique=False)
    op.create_index("ix_router_turn_queue", "router_turn", ["scope", "status", "seq"], unique=False)


def downgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    op.drop_index("ix_router_turn_queue", table_name="router_turn")
    op.drop_index(op.f("ix_router_turn_created"), table_name="router_turn")
    op.drop_table("router_turn")
    op.drop_index("ix_router_task_scope_time", table_name="router_task")
    op.drop_table("router_task")
    op.drop_table("router_outbox")
    op.drop_index(op.f("ix_router_history_scope"), table_name="router_history")
    op.drop_table("router_history")
    op.drop_table("router_conversation")
