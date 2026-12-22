"""Superuser-only administration. Commands never enter the selection queue."""

from secrets import token_hex
from time import monotonic

from arclet.alconna import Alconna, Args, Arparma, MultiVar, Option
from nonebot.adapters import Bot, Event
from nonebot.permission import SUPERUSER
from nonebot_plugin_alconna import on_alconna

from .... import lifecycle
from ....i18n import t
from ....router.binding import bind, resolve, save_group
from ....router.scope import Source
from ....storage.bindings import groups
from .. import CommandText

manage = on_alconna(
    Alconna(
        "router",
        Args["action", str]["values", MultiVar(str, "*")],
        *(
            Option("--" + key, Args["value", str])
            for key in ("mode", "batch", "trigger", "conversation", "user", "private-user")
        ),
    ),
    extensions=[CommandText],
    permission=SUPERUSER,
    use_cmd_start=True,
    block=True,
)
_pending = {}


def describe(policy):
    mode = "direct" if policy.direct else "auto"
    routes = ", ".join(sorted(policy.routes)) or "-"
    if policy.batch != "off":
        mode += f" / batch={policy.batch}"
    return f"{policy.conversation} / {policy.trigger} / {mode}: {routes}"


async def run(router, source, action, values, options):
    if action == "list":
        return "\n".join(r.spec.route_id for r in router.registry.snapshot()) or "-"
    if action in ("show", "clear-history"):
        async with router.store.tx() as db:
            current = await resolve(db, source, router.config.strategy_router_default_groups)
        if action == "show":
            return describe(current)
    if action == "group":
        async with router.store.tx() as db:
            catalog = await groups(db, source.namespace)
        command, *args = values
        if command == "list":
            return "\n".join(f"{g.name} ({g.mode}): {', '.join(g.routes)}" for g in catalog.values()) or "-"
        name, *routes = args
        if command == "create" and name not in catalog and options.keys() <= {"mode"}:
            await save_group(router, source, name, routes, expected="", **options)
        elif command in ("add", "remove") and name in catalog and routes and not options:
            group = catalog[name]
            keys = set(group.routes)
            keys = keys.union(routes) if command == "add" else keys.difference(routes)
            await save_group(router, source, name, keys, mode=group.mode, expected=group.revision)
        else:
            raise ValueError("Unknown group command")
        return t("manage.saved")
    key = (source.namespace, source.thread, source.actor)
    now = monotonic()
    for expired in [k for k, v in _pending.items() if v[0] <= now]:
        del _pending[expired]
    if action == "confirm":
        _, token, version, names, settings = _pending.pop(key)
        if values != (token,) or options:
            raise ValueError("Invalid confirmation")
        if names == "clear-history":
            async with router.store.tx() as db:
                await router.store.lock(db, source.namespace)
                policy = await resolve(db, source, router.config.strategy_router_default_groups)
                if policy.version != version:
                    raise ValueError("Scene changed")
                await router.store.clear_scene(db, policy.history)
        else:
            await bind(router, source, names, expected=version, **settings)
        return t("manage.saved")
    token = token_hex(4)
    if action == "clear-history" and current.conversation == "hybrid" and not values and not options:
        await router.store.ensure(source.namespace)
        await router.store.ensure(current.history)
        _pending[key] = (now + 120, token, current.version, action, {})
        return t("manage.confirm").format(change=action, token=token)
    if action not in ("bind", "unbind", "disable") or (action == "bind") != bool(values) or "mode" in options:
        raise ValueError("Invalid binding command")
    names = None if action == "unbind" else list(values)
    version, before, after = await bind(router, source, names, preview=True, **options)
    _pending[key] = (now + 120, token, version, names, options)
    subject = " ".join(f"--{k.replace('_', '-')} {v}" for k, v in options.items() if k in ("user", "private_user"))
    label = " ".join((action, *values, subject)).strip()
    change = f"{label}\n{describe(before)} → {describe(after)}"
    if after.batch != "off":
        change += "\n" + t("manage.batch").format(
            model=router.config.strategy_router_model or type(router.extension).__name__,
            images=router.config.strategy_router_enable_images,
            scene=after.batch == "scene",
        )
    return t("manage.confirm").format(change=change, token=token)


@manage.handle()
async def handle(bot: Bot, event: Event, result: Arparma):
    router = lifecycle.runtime
    if not router:
        return
    source = await Source.resolve(router.config.strategy_router_tenant, bot, event)
    if not source:
        return
    options = {key.replace("-", "_"): option.args["value"] for key, option in result.options.items()}
    try:
        text = await run(router, source, result.main_args["action"], tuple(result.main_args.get("values", ())), options)
    except (ValueError, KeyError):
        text = t("manage.invalid")
    await manage.finish(text)
