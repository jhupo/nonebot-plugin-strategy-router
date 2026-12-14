"""Load this file as a NoneBot plugin. The router owns its own lifecycle."""

from typing import Annotated

from nonebot import require
from nonebot.adapters import Message
from nonebot.params import CommandArg, EventMessage

require("nonebot_plugin_strategy_router")
from uniperm import NodeSpec, declare

from nonebot_plugin_strategy_router import RouteContext, RouteResult, on_route

declare(NodeSpec("demo.read", description="Use the read-only router examples"))

echo = on_route(
    "demo.echo",
    "Echo the original message",
    permission_node="demo.read",
    cmd="demo_echo",
    force_whitespace=True,
)


@echo.handle()
async def echo_message(
    message: Annotated[Message, EventMessage()],
    args: Annotated[Message | None, CommandArg()],
):
    if args is None:
        await echo.finish(message)
    await echo.finish(args or "Usage: demo_echo <text>")


report = on_route(
    "demo.report",
    "Count report attachments",
    permission_node="demo.read",
    accepts={"text", "file"},
    private_only=True,
    affinity="sticky",
)


@report.handle()
async def inspect_report(ctx: RouteContext):
    if ctx.text.casefold() == "end":
        await report.finish("Report complete.")
    files = [ref for ref in ctx.attachments if ref.kind == "file"]
    if not files:
        return RouteResult("Please upload a file.", "need_input", missing=("file",))
    # Count the native segments without opening any file or following any URL.
    return RouteResult(f"Files received: {len(files)}. Send end to finish.", "working")
