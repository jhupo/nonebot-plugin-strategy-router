import asyncio
import sys
from pathlib import Path
from typing import Annotated
from unittest.mock import AsyncMock

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, PrivateMessageEvent
from nonebot.params import EventMessage

custom = sys.argv[1] == "mention"
gateway = sys.argv[1] in ("gateway", "jev")
nonebot.init(
    driver="~none",
    command_start={"!", "!!", ""} if custom else {"/"},
    strategy_router_persist_events=custom,
    superusers={"101"},
    sqlalchemy_database_url="sqlite+aiosqlite:///" + str(Path("smoke.db").resolve().as_posix()),
    alembic_startup_check=False,
    strategy_router_enabled=True,
    strategy_router_default_groups=["suite"],
    **({} if gateway else {"strategy_router_extension": "offline"}),
    strategy_router_builtin_plugins={"api_only": [], "help": ["help"], "both": ["message", "help"]}.get(
        sys.argv[1], ["message"]
    ),
    localstore_use_cwd=True,
)
nonebot.get_driver().register_adapter(Adapter)
from tarina.lang import lang

m = nonebot.require("nonebot_plugin_strategy_router")
lang.select("en-US")
print("MODULE:", m.__file__)
plugin = nonebot.get_plugin(m.__name__)
assert not plugin.matcher
plugins = {
    p.name: p for p in nonebot.get_loaded_plugins() if p.module_name.startswith(m.__name__ + ".builtins.plugins.")
}
assert set(plugins) == set(m.plugin_config.strategy_router_builtin_plugins)
if "message" in plugins:
    assert sorted(item.priority for item in plugins["message"].matcher) == [10, 10, 90]
    assert m.load_builtin_plugin("message") is plugins["message"]
if custom:
    from nonebot_plugin_alconna import Alconna, on_alconna

    nonebot.on_command("ping", block=False)
    on_alconna(Alconna("barecmd"), block=False, use_cmd_start=False)


@m.on_route("demo", "demo").handle()
async def handler(bot: Bot, event: PrivateMessageEvent, message: Annotated[Message, EventMessage()]):
    await bot.send(event, "OK")


async def main():
    async with nonebot.get_driver()._lifespan:
        from nonebot.message import handle_event
        from nonebot_plugin_orm import _engines

        bot = Bot(nonebot.get_adapter(Adapter), "42")
        bot.send = AsyncMock(return_value={"message_id": 1})
        msg = Message("/route-help" if sys.argv[1] in ("help", "both") else "weather")
        e = PrivateMessageEvent(
            time=123,
            self_id=42,
            post_type="message",
            sub_type="friend",
            user_id=101,
            message_type="private",
            message_id=333,
            message=msg,
            original_message=msg.copy(),
            raw_message=str(msg),
            font=0,
            sender={"user_id": 101, "nickname": "A"},
            to_me=True,
        )
        from nonebot_plugin_strategy_router import lifecycle

        runtime = lifecycle.runtime
        if gateway:
            from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
            from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension

            if sys.argv[1] == "jev":
                assert isinstance(runtime.extension, JevExtension)
            else:
                assert isinstance(runtime.extension, OpenAIExtension)
                assert str(runtime.extension.client.base_url) == "https://routing.example/v1/"
                assert runtime.extension.effort == "low"
            assert runtime.extension.model == "model-example"
            assert runtime.config.strategy_router_key.get_secret_value() == "test-only"
            assert runtime.config.strategy_router_trust_env is True
            await _engines[""].dispose()
            return
        from nonebot_plugin_strategy_router.router.scope import Source
        from nonebot_plugin_strategy_router.storage.models import RouteGroup

        source = await Source.resolve("default", bot, e)
        async with runtime.store.tx() as db:
            db.add(RouteGroup(namespace=source.namespace, name="suite", routes=["demo"], mode="auto", revision="1"))
        assert runtime.extension.started == 1
        await handle_event(bot, e)
        await asyncio.gather(*tuple(runtime._running_handlers))
        if sys.argv[1] == "api_only":
            assert not bot.send.await_count
            await m.dispatch(bot, e, send=True)
            await asyncio.gather(*tuple(runtime._running_handlers))
            control = e.model_copy(update={"message_id": 334, "message": Message("/route cancel")})
            await handle_event(bot, control)
            assert bot.send.await_count == 1
            assert (await m.dispatch(bot, e)).status == "duplicate"
            # Parsing a control through the API must not install a global matcher.
            await handle_event(bot, control.model_copy(update={"message_id": 335}))
            assert bot.send.await_count == 1
            assert f"{m.__name__}.builtins.plugins.help" not in sys.modules
            assert f"{m.__name__}.builtins.plugins.message" not in sys.modules

        print("SENT", bot.send.await_args_list)
        assert bot.send.await_count == 1
        if sys.argv[1] in ("help", "both"):
            assert "demo" in str(bot.send.await_args)
            await handle_event(bot, e.model_copy(update={"message_id": 350, "message": Message("weather")}))
            await asyncio.gather(*tuple(runtime._running_handlers))
            assert bot.send.await_count == (2 if sys.argv[1] == "both" else 1)
        else:
            assert bot.send.await_args.args[1] == "OK"
        assert runtime.config.strategy_router_persist_events is custom
        if custom:
            for mid, raw in enumerate(
                (
                    "!assist status",
                    "!!assist status",
                    "cancel",
                    "!other foo",
                    "!!assistant status",
                    "weather",
                    "ping other",
                    "barecmd",
                ),
                400,
            ):
                current = PrivateMessageEvent.model_validate(e.model_dump()).model_copy(
                    update={
                        "message": Message(raw),
                        "original_message": Message(raw),
                        "raw_message": raw,
                        "message_id": mid,
                    }
                )
                bot.send.reset_mock()
                await handle_event(bot, current)
                await asyncio.gather(*tuple(runtime._running_handlers))
                assert bot.send.await_count == int(mid in (402, 405)), raw
    await _engines[""].dispose()
    await runtime.aclose()
    assert runtime.extension.closed == 1


asyncio.run(main())
