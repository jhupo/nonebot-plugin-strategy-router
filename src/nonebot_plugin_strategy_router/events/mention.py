"""Natural messages addressed to the bot. Imported only in mention mode."""

from nonebot import on_message
from nonebot.rule import to_me

from ..config import plugin_config
from . import submit

message = on_message(
    rule=to_me(),
    handlers=[submit],
    block=False,
    priority=plugin_config.strategy_router_message_priority,
)
