"""Read-only input and command detection shared by all entry points."""

from dataclasses import dataclass, field

from arclet.alconna import command_manager
from nonebot import get_driver
from nonebot.adapters import Bot, Event
from nonebot.consts import CMD_KEY, PREFIX_KEY
from nonebot.rule import TrieRule
from nonebot.typing import T_State

from ..types import Attachment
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

    def ensure_prefix(self, bot: Bot) -> None:
        """Host dispatch and restored prompts may bypass NoneBot's handle_event()."""
        if PREFIX_KEY not in self.state and (self.notice or self.event.get_message()):
            TrieRule.get_value(bot, self.event, self.state)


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


def is_command(bot: Bot, request: Input, name: str) -> bool:
    text = request.text
    starts = get_driver().config.command_start
    if "" in starts:
        request.ensure_prefix(bot)
    if request.state.get(PREFIX_KEY, {}).get(CMD_KEY):
        return True
    if not text:
        return False
    if text.startswith(tuple(p for p in starts if p)):
        return True
    head = text.split(maxsplit=1)[0]
    if "" in starts and head == name:
        return True
    # Check literal Alconna headers without parsing or executing another plugin's command.
    return any(
        isinstance(cmd.command, str)
        and head.endswith(cmd.command)
        and any(isinstance(prefix, str) and head == prefix + cmd.command for prefix in (cmd.prefixes or [""]))
        for cmd in command_manager.get_commands()
    )
