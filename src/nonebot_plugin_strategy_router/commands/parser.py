"""One Alconna grammar shared by the matcher and explicit host dispatch."""

from functools import cache

from arclet.alconna import Alconna, AllParam, Args, Arparma, CommandMeta, namespace
from nonebot import get_driver
from nonebot_plugin_alconna import UniMessage

from ..i18n import command_name, msg

ACTIONS = ("new", "resume", "status", "tasks", "cancel", "forget")


@cache
def grammar(name: str) -> Alconna:
    starts = sorted(get_driver().config.command_start, key=len, reverse=True)
    if not starts:
        raise ValueError("COMMAND_START must contain at least one prefix")
    with namespace("strategy_router") as ns:
        ns.enable_message_cache = False
        ns.disable_builtin_options = {"help", "shortcut", "completion"}
        return Alconna(
            starts,
            name,
            Args["action?", list(ACTIONS)]["body?", AllParam],
            separators=" \t\r\n",
            meta=CommandMeta(
                description=msg.plugin.description(), usage=msg.plugin.usage(command=command_name())
            ),
        )


def parse_command(
    name: str, text: str, attachments: bool, parsed: Arparma | None = None
) -> tuple[str, str]:
    result = parsed if parsed is not None else grammar(name).parse(UniMessage(text))
    if not result.matched:
        raise ValueError("Not a router command")
    action = result.main_args.get("action", "")
    body = UniMessage(result.main_args.get("body", [])).extract_plain_text().strip()
    if not attachments and action == "forget" and body in ("yes", "no"):
        return action, body
    if attachments or action not in ACTIONS or (action != "resume" and body):
        return "invalid", ""
    if action == "resume" and len(body.split()) != 1:
        return "invalid", ""
    return action, body
