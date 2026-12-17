from nonebot_plugin_alconna import Extension, UniMessage


class CommandText(Extension):
    priority = 0
    id = "strategy_router.command"

    async def message_provider(self, event, state, bot, use_origin=False):
        return UniMessage(event.get_plaintext().strip())
