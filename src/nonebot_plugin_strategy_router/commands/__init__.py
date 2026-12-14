"""Alconna task controls. Only the explicit host API parses outside the matcher."""

from arclet.alconna import Alconna, Args, Arparma, CommandMeta, Option, namespace
from nonebot import get_driver
from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Extension, Match, UniMessage, on_alconna

from ..config import Config, plugin_config
from ..events import submit
from ..i18n import msg


class CommandText(Extension):
    """Avoid reusing a cached message when platform IDs collide across users."""

    id = "strategy_router.command_text"
    priority = 0

    async def message_provider(self, event, state, bot, use_origin=False):
        return UniMessage(event.get_plaintext().strip())


with namespace("strategy_router") as ns:
    ns.enable_message_cache = False
    ns.disable_builtin_options = {"help", "shortcut", "completion"}
    starts = get_driver().config.command_start
    if not starts:
        raise ValueError("COMMAND_START must contain at least one prefix")
    # API-only hosts have no matcher to inject the NoneBot prefixes.
    prefixes = list(starts) if plugin_config.strategy_router_entry == "api_only" else []
    command = Alconna(
        prefixes,
        plugin_config.strategy_router_command,
        Option("status", help_text=msg.help.status.cast()),
        Option("tasks", help_text=msg.help.tasks.cast()),
        Option("new", help_text=msg.help.new.cast()),
        Option(
            "resume", Args["task_id", str], separators=" \t\r\n", help_text=msg.help.resume.cast()
        ),
        Option("cancel", help_text=msg.help.cancel.cast()),
        Option(
            "forget",
            Args["answer?", ["yes", "no"]],
            separators=" \t\r\n",
            help_text=msg.help.forget.cast(),
        ),
        separators=" \t\r\n",
        meta=CommandMeta(description=msg.plugin.description.cast()),
    )


def _single_action(result: Arparma, text: str) -> bool:
    # Alconna merges repeated options. Reject both repeated and mixed controls.
    return (
        result.matched
        and len(result.options) == 1
        and len(text.split()) == 2 + len(result.all_matched_args)
    )


def from_text(text: str) -> tuple[str, str]:
    """Compatibility entry for dispatch(command=True), using the very same Alconna."""
    result = command.parse(UniMessage(text))
    if not result.head_matched:
        raise ValueError("Not a router command")
    if not _single_action(result, text):
        return "invalid", ""
    action, option = next(iter(result.options.items()))
    return action, option.args.get("task_id", option.args.get("answer", ""))


def setup(config: Config) -> None:
    route = on_alconna(
        command,
        extensions=[CommandText],
        use_cmd_start=True,
        use_cmd_sep=False,
        skip_for_unmatch=False,
        auto_send_output=False,
        block=False,
        priority=config.strategy_router_command_priority,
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
