"""Scope routing groups and record the actor and policy of each new turn."""

import sqlalchemy as sa
from alembic import op

revision = "0002_route_bindings"
down_revision = "0001_strategy_router"
branch_labels = None
depends_on = None


def upgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    for table, key, fields in (
        (
            "router_group",
            "name",
            [sa.Column("routes", sa.JSON(), nullable=False), sa.Column("mode", sa.String(8), nullable=False)],
        ),
        (
            "router_binding",
            "subject",
            [
                sa.Column("groups", sa.JSON(none_as_null=True)),
                sa.Column("conversation", sa.String(12), nullable=False),
                sa.Column("trigger", sa.String(8), nullable=False),
                sa.Column("generation", sa.String(32), nullable=False),
            ],
        ),
    ):
        op.create_table(
            table,
            sa.Column("namespace", sa.String(64), primary_key=True),
            sa.Column(key, sa.String(64), primary_key=True),
            *fields,
            sa.Column("revision", sa.String(32), nullable=False),
            info={"bind_key": "nonebot_plugin_strategy_router"},
        )
    for field in ("actor", "policy"):
        op.add_column("router_turn", sa.Column(field, sa.String(64)))


def downgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    for field in ("policy", "actor"):
        op.drop_column("router_turn", field)
    op.drop_table("router_binding")
    op.drop_table("router_group")
