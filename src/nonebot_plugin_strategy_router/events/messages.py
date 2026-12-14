"""Native message entry, and the read-only input view used by all entry points."""

from dataclasses import dataclass, field

from arclet.alconna import command_manager
from nonebot import get_driver, on_message
from nonebot.adapters import Bot, Event
from nonebot.matcher import Matcher
from nonebot.params import Command
from nonebot.rule import Rule, TrieRule, to_me
from nonebot.typing import T_State

from ..config import Config
from ..types import Attachment
from . import submit
from .attachments import inspect_segments


@dataclass(frozen=True, slots=True)
class Input:
    event: Event
    text: str
    attachments: tuple[Attachment, ...]
    command: str = ""
    target: str | None = None
    notice: bool = False
    state: T_State = field(default_factory=dict, repr=False, compare=False)


def capture(event, *, target=None, state=None):
    state = dict(state or {})
    if event.get_type() == "notice":
        if not target:
            raise ValueError("Notices need an explicit route")
        return Input(event, "", (), target=target, notice=True, state=state)
    if event.get_type() != "message":
        raise ValueError("Unsupported event")
    message = event.get_message()
    text = event.get_plaintext().strip()
    refs = inspect_segments(message)
    return Input(event, text, refs, target=target, state=state)


def is_command(bot: Bot, event: Event, text: str, name: str) -> bool:
    starts = get_driver().config.command_start
    if not text:
        return False
    if text.startswith(tuple(p for p in starts if p)):
        return True
    head = text.split(maxsplit=1)[0]
    if "" in starts and (
        head == name or (event.get_message() and TrieRule.get_value(bot, event, {})["command"])
    ):
        return True
    # Check literal Alconna headers without parsing or executing another plugin's command.
    return any(
        isinstance(cmd.command, str)
        and head.endswith(cmd.command)
        and any(
            isinstance(prefix, str) and head == prefix + cmd.command
            for prefix in (cmd.prefixes or [""])
        )
        for cmd in command_manager.get_commands()
    )


def setup(config: Config) -> None:
    async def eligible(event: Event, cmd: tuple[str, ...] | None = Command()) -> bool:
        text = event.get_plaintext().strip()
        if cmd:
            return False
        return bool(text or inspect_segments(event.get_message()))

    matcher = on_message(
        rule=to_me() & Rule(eligible), block=False, priority=config.strategy_router_message_priority
    )

    @matcher.handle()
    async def run(bot: Bot, event: Event, matcher: Matcher):
        await submit(bot, event, matcher)
