from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_roundtrip():
    revision = import_module("nonebot_plugin_strategy_router.migrations.0001_initial")
    engine = create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        revision.upgrade("other")
        assert inspect(conn).get_table_names() == []
        revision.upgrade()
        assert len(inspect(conn).get_table_names()) == 5
        assert inspect(conn).get_unique_constraints("router_turn")[0]["column_names"] == [
            "scope",
            "seq",
        ]
        bindings = import_module("nonebot_plugin_strategy_router.migrations.0002_route_bindings")
        conn.exec_driver_sql(
            "INSERT INTO router_conversation(scope,serial,epoch,version,expires) VALUES ('kept',0,0,0,0)"
        )
        bindings.upgrade()
        assert len(inspect(conn).get_table_names()) == 7
        assert {"actor", "policy"} <= {col["name"] for col in inspect(conn).get_columns("router_turn")}
        batch = import_module("nonebot_plugin_strategy_router.migrations.0003_batch_routing")
        batch.upgrade()
        assert "router_batch" in inspect(conn).get_table_names()
        assert {"batch_id", "batch_pos", "leader_id"} <= {
            col["name"] for col in inspect(conn).get_columns("router_turn")
        }
        batch.downgrade()
        bindings.downgrade()
        assert conn.exec_driver_sql("SELECT scope FROM router_conversation").scalar() == "kept"
        revision.downgrade()
        assert not inspect(conn).get_table_names()
    engine.dispose()
