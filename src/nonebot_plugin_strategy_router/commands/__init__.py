"""Alconna command matcher. Never reconstruct the handler message from parsed args."""

from arclet.alconna import Arparma
from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Extension, UniMessage, on_alconna

from ..config import Config
from ..events import submit
from .parser import grammar


class CommandText(Extension):
    """Parse this event only, not a cached message with the same platform ID."""

    id = "strategy_router.command_text"
    priority = 0

    async def message_provider(self, event, state, bot, use_origin=False):
        return UniMessage(event.get_plaintext().strip())


def setup(config: Config) -> None:
    matcher = on_alconna(
        grammar(config.strategy_router_command),
        extensions=[CommandText],
        # The shared grammar already includes COMMAND_START for API-only dispatch.
        use_cmd_start=False,
        use_cmd_sep=False,
        auto_send_output=False,
        block=False,
        priority=config.strategy_router_command_priority,
    )

    @matcher.handle()
    async def run(bot: Bot, event: Event, matcher: Matcher, arp: Arparma):
        await submit(bot, event, matcher, parsed=arp)
