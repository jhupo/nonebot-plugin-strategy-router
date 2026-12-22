"""Store opt-in window settings, frozen decisions and source membership."""

import sqlalchemy as sa
from alembic import op

revision = "0003_batch_routing"
down_revision = "0002_route_bindings"
branch_labels = None
depends_on = None


def upgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    op.add_column("router_binding", sa.Column("batch", sa.String(8), nullable=False, server_default="off"))
    for field, kind in (("batch_id", sa.String(32)), ("leader_id", sa.String(64)), ("batch_pos", sa.Integer())):
        op.add_column("router_turn", sa.Column(field, kind))
    op.create_index("ix_router_turn_batch", "router_turn", ["batch_id", "batch_pos"])
    op.create_index("ix_router_turn_leader_id", "router_turn", ["leader_id"])
    op.create_table(
        "router_batch",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("bucket", sa.String(64), nullable=False),
        sa.Column("token", sa.String(32), nullable=False),
        sa.Column("expires", sa.Float(53), nullable=False),
        sa.Column("sealed", sa.Float(53), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        info={"bind_key": "nonebot_plugin_strategy_router"},
    )
    op.create_index("ix_router_batch_expiry", "router_batch", ["status", "expires"])


def downgrade(name: str = "") -> None:
    if name not in ("", "nonebot_plugin_strategy_router"):
        return
    op.drop_table("router_batch")
    for index in ("ix_router_turn_batch", "ix_router_turn_leader_id"):
        op.drop_index(index, table_name="router_turn")
    for field in ("batch_id", "leader_id", "batch_pos"):
        op.drop_column("router_turn", field)
    op.drop_column("router_binding", "batch")
