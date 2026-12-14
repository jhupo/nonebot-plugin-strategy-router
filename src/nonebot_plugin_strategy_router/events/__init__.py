"""Shared hand-off from native matchers to the application service."""

from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher


async def submit(
    bot: Bot, event: Event, matcher: Matcher, *, action: str = "", argument: str = ""
) -> None:
    from ..lifecycle import runtime

    if runtime and str(event.get_user_id()) != str(bot.self_id):
        await runtime.dispatch(
            bot,
            event,
            control=(action, argument) if action else None,
            send=True,
            accepted=matcher.stop_propagation,
        )
