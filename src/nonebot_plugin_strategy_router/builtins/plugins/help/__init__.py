from math import ceil

from arclet.alconna import Alconna, Args
from nonebot.adapters import Bot, Event
from nonebot.permission import SUPERUSER
from nonebot_plugin_alconna import Match, on_alconna

from .... import list_routes
from ....i18n import t
from .. import CommandText

help_route = on_alconna(
    Alconna("route-help", Args["query?", str]),
    extensions=[CommandText],
    permission=SUPERUSER,
    use_cmd_start=True,
    block=True,
)


@help_route.handle()
async def show(bot: Bot, event: Event, query: Match[str]):
    routes = await list_routes(bot, event)
    value = query.result if query.available else "1"
    if not value.isascii() or not value.isdigit() or len(value) > 6:
        routes = [r for r in routes if r.route_id == value]
        value = "1"
    page = int(value)
    size = 10
    total = ceil(len(routes) / size)
    if not 1 <= page <= total:
        await help_route.finish(t("help.missing"))
    lines = [f"{r.route_id} · {r.description}" for r in routes[(page - 1) * size : page * size]]
    lines.append(t("help.page").format(page=page, total=total))
    await help_route.finish("\n".join(lines))
