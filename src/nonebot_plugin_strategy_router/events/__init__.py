"""Shared hand-off from native matchers to the application service."""

from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher


async def submit(bot: Bot, event: Event, matcher: Matcher, *, parsed=None) -> None:
    from ..lifecycle import runtime

    if runtime and str(event.get_user_id()) != str(bot.self_id):
        await runtime.dispatch(
            bot,
            event,
            command=parsed is not None,
            parsed=parsed,
            send=True,
            accepted=matcher.stop_propagation,
        )
