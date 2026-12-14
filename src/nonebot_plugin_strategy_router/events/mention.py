"""Natural messages addressed to the bot. Imported only in mention mode."""

from nonebot import on_message
from nonebot.adapters import Event
from nonebot.params import Command
from nonebot.rule import Rule, to_me

from ..config import plugin_config
from . import submit
from .attachments import inspect_segments


async def eligible(event: Event, cmd: tuple[str, ...] | None = Command()) -> bool:
    if cmd:
        return False
    return bool(event.get_plaintext().strip() or inspect_segments(event.get_message()))


message = on_message(
    rule=to_me() & Rule(eligible),
    handlers=[submit],
    block=False,
    priority=plugin_config.strategy_router_message_priority,
)
