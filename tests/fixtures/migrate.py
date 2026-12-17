import asyncio
from argparse import Namespace
from pathlib import Path
from uuid import uuid4

import nonebot

nonebot.init(
    driver="~none",
    sqlalchemy_database_url="sqlite+aiosqlite:///" + Path(uuid4().hex + ".db").absolute().as_posix(),
    localstore_use_cwd=True,
)
from nonebot.adapters.onebot.v11 import Adapter

nonebot.get_driver().register_adapter(Adapter)
router = nonebot.require("nonebot_plugin_strategy_router")
import sys

assert not any(name.endswith((".builtins.extensions.openai", ".builtins.extensions.jev")) for name in sys.modules)
assert asyncio.run(router.dispatch(None, None)).status == "disabled"
assert not nonebot.get_plugin(router.__name__).matcher
assert f"{router.__name__}.commands.control" not in sys.modules
assert f"{router.__name__}.events.mention" not in sys.modules
from nonebot_plugin_orm import _init_orm, migrate
from sqlalchemy.util import greenlet_spawn


async def main():
    _init_orm()
    from nonebot_plugin_orm import _engines

    for fn in [migrate.upgrade, migrate.check]:
        opts = Namespace(cmd=(fn, [], []))
        with migrate.AlembicConfig(cmd_opts=opts) as cfg:
            await greenlet_spawn(fn, cfg)
    await _engines[""].dispose()


asyncio.run(main())
