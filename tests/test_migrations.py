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
        revision.downgrade()
        assert not inspect(conn).get_table_names()
    engine.dispose()
