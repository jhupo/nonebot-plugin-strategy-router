from arclet.alconna import command_manager
from nonebot import get_driver, on_fullmatch, on_message
from nonebot.adapters import Bot, Event
from nonebot.consts import CMD_KEY, PREFIX_KEY
from nonebot.matcher import Matcher
from nonebot.rule import to_me
from nonebot.typing import T_State

from .... import (
    cancel_task,
    forget_tasks,
    get_active_task,
    lifecycle,
    list_routes,
    list_tasks,
    pause_task,
    pending_choice,
    resume_task,
)
from ....i18n import msg, t, words
from ....router.context import Input, capture
from ....runtime.log import log_ignored

controls = {
    phrase: action for action in ("pause", "cancel", "resume", "status", "tasks", "forget") for phrase in words(action)
}


def is_command(bot: Bot, request: Input) -> bool:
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
    # Check literal Alconna headers without parsing or executing another plugin's command.
    return any(
        isinstance(cmd.command, str)
        and head.endswith(cmd.command)
        and any(isinstance(prefix, str) and head == prefix + cmd.command for prefix in (cmd.prefixes or [""]))
        for cmd in command_manager.get_commands()
    )


def is_control_message(bot: Bot, event: Event, state: T_State) -> bool:
    if event.get_plaintext().strip().casefold() not in controls:
        return False
    req = capture(event, bot=bot, state=state)
    return not req.attachments and not is_command(bot, req)


control = on_fullmatch(
    tuple(controls),
    ignorecase=True,
    rule=to_me() & is_control_message,
    priority=10,
    block=False,
)
message = on_message(priority=90, block=False)


def describe(tasks):
    return (
        "\n".join(f"{task.task_id[:10]} · {task.route_id} · {t('status.' + task.status)}" for task in tasks[:30])
        or msg.task.none()
    )


@control.handle()
async def handle_control(bot: Bot, event: Event, matcher: Matcher):
    action = controls[event.get_plaintext().strip().casefold()]
    if action in ("pause", "cancel", "forget"):
        result = await {"pause": pause_task, "cancel": cancel_task, "forget": forget_tasks}[action](bot, event)
    elif action == "status":
        task = await get_active_task(bot, event)
        if not task and not await list_routes(bot, event):
            return
        matcher.stop_propagation()
        await matcher.finish(describe([task] if task else []))
    else:
        tasks = await list_tasks(bot, event)
        if action == "resume":
            tasks = [task for task in tasks if task.status == "suspended"]
        if not tasks and not await list_routes(bot, event):
            return
        if action == "tasks" or len(tasks) != 1:
            matcher.stop_propagation()
            await matcher.finish(describe(tasks))
        result = await resume_task(bot, event, tasks[0].task_id)
    if result.accepted:
        matcher.stop_propagation()
        if result.message:
            await matcher.finish(result.message)


@message.handle()
async def handle_message(bot: Bot, event: Event, matcher: Matcher, state: T_State):
    text = event.get_plaintext().strip().casefold()
    controls_or_choices = controls.keys() | words("yes") | words("no") | {"1", "2", "3", "4", "5"}
    req = (
        capture(event, bot=bot, state=state)
        if text in controls_or_choices
        else Input(event, event.get_plaintext().strip(), (), state=state)
    )
    if is_command(bot, req):
        log_ignored(bot, event, "command")
        return
    if not req.attachments and text in controls:
        log_ignored(bot, event, "control_bypass")
        return
    choice = None
    if not req.attachments and text in words("yes") | words("no") | {"1", "2", "3", "4", "5"}:
        pending = await pending_choice(bot, event) if event.is_tome() else None
        if pending:
            kind, token = pending
            answer = "confirm" if text in words("yes") else "reject" if text in words("no") else int(text)
            if kind == "forget" and answer == "confirm":
                result = await forget_tasks(bot, event, token=token)
                if result.accepted:
                    matcher.stop_propagation()
                    if result.message:
                        await matcher.finish(result.message)
                return
            choice = (token, answer)
    if lifecycle.runtime is None:
        return
    result = await lifecycle.runtime.dispatch(bot, event, state=state, choice=choice, send=True, automatic=True)
    if result.accepted:
        matcher.stop_propagation()
