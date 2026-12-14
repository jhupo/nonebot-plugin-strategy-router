"""Native Alconna matcher for the router's task controls."""

from arclet.alconna import Arparma
from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Extension, Match, UniMessage, on_alconna

from ..config import plugin_config
from ..events import submit
from . import _single_action, command


class CommandText(Extension):
    """Avoid reusing a cached message when platform IDs collide across users."""

    id = "strategy_router.command_text"
    priority = 0

    async def message_provider(self, event, state, bot, use_origin=False):
        return UniMessage(event.get_plaintext().strip())


route = on_alconna(
    command,
    extensions=[CommandText],
    use_cmd_start=True,
    use_cmd_sep=False,
    skip_for_unmatch=False,
    auto_send_output=False,
    block=False,
    priority=plugin_config.strategy_router_command_priority,
)


@route.handle()
async def validate(bot: Bot, event: Event, matcher: Matcher, result: Arparma):
    if not _single_action(result, event.get_plaintext()):
        await submit(bot, event, matcher, action="invalid")
        await matcher.finish()


@route.assign("status")
async def status(bot: Bot, event: Event, matcher: Matcher):
    await submit(bot, event, matcher, action="status")


@route.assign("tasks")
async def tasks(bot: Bot, event: Event, matcher: Matcher):
    await submit(bot, event, matcher, action="tasks")


@route.assign("new")
async def new(bot: Bot, event: Event, matcher: Matcher):
    await submit(bot, event, matcher, action="new")


@route.assign("resume")
async def resume(bot: Bot, event: Event, matcher: Matcher, task_id: str):
    await submit(bot, event, matcher, action="resume", argument=task_id)


@route.assign("cancel")
async def cancel(bot: Bot, event: Event, matcher: Matcher):
    await submit(bot, event, matcher, action="cancel")


@route.assign("forget")
async def forget(bot: Bot, event: Event, matcher: Matcher, answer: Match[str]):
    await submit(
        bot, event, matcher, action="forget", argument=answer.result if answer.available else ""
    )
