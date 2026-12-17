"""Load this file as a NoneBot plugin. The router owns its own lifecycle."""

from typing import Annotated

from nonebot import on_command, require
from nonebot.adapters import Bot, Event, Message
from nonebot.params import CommandArg, EventMessage

require("nonebot_plugin_strategy_router")


from nonebot_plugin_strategy_router import RouteContext, RouteResult, list_routes, on_route

echo = on_route(
    "demo.echo",
    "Echo the original message",
)


@echo.handle()
async def echo_message(message: Annotated[Message, EventMessage()]):
    await echo.finish(message)


async def can_echo(bot: Bot, event: Event) -> bool:
    return any(route.route_id == "demo.echo" for route in await list_routes(bot, event))


shortcut = on_command("demo_echo", permission=can_echo, force_whitespace=True)


@shortcut.handle()
async def echo_argument(args: Annotated[Message, CommandArg()]):
    await shortcut.finish(args)


report = on_route(
    "demo.report",
    "Count report attachments",
    shareable=True,
    accepts={"text", "file"},
    affinity="sticky",
)


@report.handle()
async def inspect_report(ctx: RouteContext):
    if ctx.text.casefold() == "end":
        await report.finish("Report complete.")
    files = [ref for ref in ctx.attachments if ref.kind == "file"]
    if not files:
        return RouteResult(message="Please upload a file.", status="need_input", missing=("file",))
    # Count the native segments without opening any file or following any URL.
    return RouteResult(message=f"Files received: {len(files)}. Send end to finish.", status="working")
