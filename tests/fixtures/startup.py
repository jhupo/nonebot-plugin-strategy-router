import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import nonebot
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, PrivateMessageEvent

custom = sys.argv[1] == "mention"
gateway = sys.argv[1] in ("gateway", "jev")
nonebot.init(
    driver="~none",
    command_start={"!", "!!", ""} if custom else {"/"},
    strategy_router_command="assist" if custom else "route",
    strategy_router_persist_events=custom,
    superusers={"101"},
    sqlalchemy_database_url="sqlite+aiosqlite:///" + str(Path("smoke.db").resolve().as_posix()),
    alembic_startup_check=False,
    strategy_router_enabled=True,
    strategy_router_message_priority=83,
    strategy_router_command_priority=13,
    **({} if gateway else {"strategy_router_provider": "offline"}),
    **({} if custom or gateway else {"strategy_router_entry": sys.argv[1]}),
    localstore_use_cwd=True,
)
nonebot.get_driver().register_adapter(Adapter)
from tarina.lang import lang

m = nonebot.require("nonebot_plugin_strategy_router")
lang.select("en-US")
print("MODULE:", m.__file__)
plugin = nonebot.get_plugin(m.__name__)
expected = {"api_only": [], "command": [13]}.get(sys.argv[1], [13, 83])
assert sorted(item.priority for item in plugin.matcher) == expected, plugin.matcher
if custom:
    from nonebot_plugin_alconna import Alconna, on_alconna

    nonebot.on_command("ping", block=False)
    on_alconna(Alconna("barecmd"), block=False, use_cmd_start=False)


@m.on_route("demo", "demo", permission_node="router.use").handle()
async def handler(message):
    return "OK"


async def main():
    async with nonebot.get_driver()._lifespan:
        from nonebot.message import handle_event
        from nonebot_plugin_orm import _engines

        bot = Bot(nonebot.get_adapter(Adapter), "42")
        bot.send = AsyncMock(return_value={"message_id": 1})
        msg = Message("/route status" if sys.argv[1] == "command" else "weather")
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
            from nonebot_plugin_strategy_router.providers.jev import JevProvider
            from nonebot_plugin_strategy_router.providers.openai import OpenAIProvider

            if sys.argv[1] == "jev":
                assert isinstance(runtime.provider, JevProvider)
                assert runtime.provider.url == "https://routing.example/v1/systemone"
            else:
                assert isinstance(runtime.provider, OpenAIProvider)
                assert runtime.provider.url == "https://routing.example/v1/responses"
                assert runtime.provider.reasoning_effort == "low"
            assert runtime.provider.model == "model-example"
            assert runtime.config.strategy_router_key.get_secret_value() == "test-only"
            assert runtime.config.strategy_router_trust_env is True
            await _engines[""].dispose()
            return
        assert runtime.provider.started == 1
        await handle_event(bot, e)
        if sys.argv[1] == "api_only":
            assert not bot.send.await_count
            await m.dispatch(bot, e, send=True)
            control = e.model_copy(update={"message_id": 334, "message": Message("/route status")})
            await handle_event(bot, control)
            assert bot.send.await_count == 1
            assert (await m.dispatch(bot, control, command=True)).status == "status"
            assert (await m.dispatch(bot, control, command=True)).status == "duplicate"
            # Parsing a control through the API must not install a global matcher.
            await handle_event(bot, control.model_copy(update={"message_id": 335}))
            assert bot.send.await_count == 1
            assert f"{m.__name__}.commands.control" not in sys.modules
            assert f"{m.__name__}.events.mention" not in sys.modules

        print("SENT", bot.send.await_args_list)
        assert bot.send.await_count == 1
        if sys.argv[1] == "command":
            assert bot.send.await_args.args[1] == "No tasks are available."
            await handle_event(
                bot, e.model_copy(update={"message_id": 350, "message": Message("weather")})
            )
            assert bot.send.await_count == 1
            for mid, text in enumerate(("/route forget", "/route forget yes"), 351):
                msg = Message(text)
                await handle_event(
                    bot,
                    e.model_copy(
                        update={
                            "message_id": mid,
                            "message": msg,
                            "original_message": msg.copy(),
                            "raw_message": text,
                        }
                    ),
                )
            assert bot.send.await_count == 3
            assert "forget yes" in bot.send.await_args_list[1].args[1]
            assert bot.send.await_args.args[1] == "Tasks and history cleared for this conversation."
        else:
            assert bot.send.await_args.args[1] == "OK"
        assert runtime.config.strategy_router_persist_events is custom
        if custom:
            assert runtime.config.strategy_router_entry == "mention"
            from nonebot_plugin_strategy_router.i18n import command_name
            from nonebot_plugin_strategy_router.i18n import msg as translations

            assert "!assist" in translations.command.empty(command=command_name())
            for mid, raw in enumerate(
                (
                    "!assist status",
                    "!!assist status",
                    "assist status",
                    "!other foo",
                    "!!assistant status",
                    "weather",
                    "ping other",
                    "barecmd",
                ),
                400,
            ):
                msg = Message(raw)
                current = e.model_copy(
                    update={
                        "message": msg,
                        "original_message": msg.copy(),
                        "raw_message": raw,
                        "message_id": mid,
                    }
                )
                bot.send.reset_mock()
                await handle_event(bot, current)
                expected = int(mid not in (403, 404, 406, 407))
                if not expected:
                    assert (await m.dispatch(bot, current)).status == "ignored"
                assert bot.send.await_count == expected, (raw, bot.send.await_args_list)
                if mid < 403:
                    assert bot.send.await_args.args[1] != "OK"
                    direct = current.model_copy(update={"message_id": mid + 100})
                    result = await m.dispatch(bot, direct, command=True)
                    assert (
                        result.status == "status" and result.message == bot.send.await_args.args[1]
                    )
            assert (
                await m.dispatch(
                    bot, e.model_copy(update={"message": Message("/assist status")}), command=True
                )
            ).status == "invalid"
    await _engines[""].dispose()
    await runtime.aclose()
    assert runtime.provider.closed == 1


asyncio.run(main())
