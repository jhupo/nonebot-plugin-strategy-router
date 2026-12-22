"""Resolve the deployment boundary before evaluating any business matcher."""

import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace

from nonebot.permission import SUPERUSER

from ..extension import BatchExtension
from ..matcher import RouteMatches
from ..runtime.log import emit, received, trace_id
from ..storage import bindings as storage
from ..storage.models import RouteBinding
from .scope import Source, digest, identify


@dataclass(frozen=True, slots=True)
class Policy:
    routes: frozenset[str]
    conversation: str
    trigger: str
    direct: bool
    version: str
    history: str
    groups: tuple[str, ...]
    batch: str = "off"

    @property
    def shared(self):
        return self.conversation == "shared"


async def resolve(db, source, defaults):
    rows = await storage.bindings(db, source.namespace, source.subjects)
    return await _policy(db, source, defaults, rows, source.subjects)


async def _policy(db, source, defaults, rows, subjects):
    primary, *limits = subjects
    base = rows.get(primary)
    names = tuple(base.groups) if base and base.groups is not None else defaults
    restrictions = [rows[k].groups for k in limits if k in rows and rows[k].groups is not None]
    catalog = await storage.groups(db, source.namespace, set(names).union(*restrictions))

    def expand(keys):
        return {route for k in keys if k in catalog for route in catalog[k].routes}

    allowed = expand(names)
    for limit in restrictions:
        allowed.intersection_update(expand(limit))
    direct = any(catalog[k].mode == "direct" for k in names if k in catalog)
    if direct and len(names) != 1:
        allowed.clear()
    conversation = base.conversation if base and not source.private else "personal"
    trigger = base.trigger if base and not source.private else "mention"
    history = digest(
        "scene",
        source.namespace,
        source.thread,
        base.generation if base else "initial",
        conversation,
        sorted((k, catalog[k].revision) for k in names if k in catalog),
    )
    version = digest(
        history,
        names,
        [(k, rows[k].revision) for k in subjects if k in rows],
        [(k, v.revision) for k, v in catalog.items()],
    )
    return Policy(
        frozenset(allowed),
        conversation,
        trigger,
        direct,
        version,
        history,
        names,
        base.batch if base and not source.private else "off",
    )


class Access:
    def __init__(self, bot, event, store):
        self.bot, self.event, self.store = bot, event, store
        self.matches = RouteMatches(bot)
        self._logged_permissions = {}

    async def authenticate(self, *, event_id=None, log_received=False):
        self.source = None
        try:
            self.source = await Source.resolve(self.store.config.strategy_router_tenant, self.bot, self.event)
        finally:
            if log_received:
                received(self.bot, self.event, self.source.session_type if self.source else "unknown")
        if not self.source:
            return False
        async with self.store.tx() as db:
            self.policy = await resolve(db, self.source, self.store.config.strategy_router_default_groups)
        self.identity = identify(
            self.bot, self.event, self.source, self.policy, await SUPERUSER(self.bot, self.event), event_id
        )
        return True

    async def recheck(self, db=None):
        if db is None:
            async with self.store.tx() as session:
                return await self.recheck(session)
        return self.policy == await resolve(db, self.source, self.store.config.strategy_router_default_groups)

    def candidates(self, registry):
        for key in sorted(self.policy.routes):
            if route := registry.get(key):
                yield route

    def owns(self, task):
        return not self.policy.shared or self.identity.admin or task.details.get("owner") == self.source.actor

    async def permits(self, binding, event=None):
        spec = binding.spec
        allowed = False
        if spec.route_id in self.policy.routes and (not self.policy.shared or spec.shareable):
            async with AsyncExitStack() as stack:
                allowed = await binding.check_perm(self.bot, event if event is not None else self.event, stack, {})
        if trace_id.get() and self._logged_permissions.get(spec.route_id) != allowed:
            self._logged_permissions[spec.route_id] = allowed
            emit("permission", "allowed" if allowed else "denied", route=spec.route_id)
        return allowed


async def save_group(router, source, name, routes, *, mode="auto", expected=None):
    """Replace a group atomically. The host must authorize administrative calls."""
    keys = sorted(set(routes))
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", name) or mode not in ("direct", "auto"):
        raise ValueError("Invalid group")
    if any(not router.registry.get(k) for k in keys) or (mode == "direct" and len(keys) != 1):
        raise ValueError("Invalid route selection")
    async with storage.edit(router.store, source.namespace) as db:
        await storage.save_group(db, source.namespace, name, keys, mode, expected)
    await router.windows.invalidate(source.namespace)
    emit("configuration", "group_saved", group=name, mode=mode, count=len(keys))


async def bind(
    router,
    source,
    names,
    *,
    conversation="personal",
    trigger="mention",
    batch="off",
    user=None,
    private_user=None,
    preview=False,
    expected=None,
):
    """None restores defaults; an empty list explicitly disables the subject."""
    if conversation not in ("personal", "shared", "hybrid") or trigger not in ("mention", "all"):
        raise ValueError("Invalid conversation settings")
    if batch not in ("off", "actor", "scene") or (
        batch != "off"
        and (
            trigger != "all"
            or not names
            or (batch == "scene" and conversation == "personal")
            or not isinstance(router.extension, BatchExtension)
        )
    ):
        raise ValueError("Batch routing requires a supported extension and an ambient scene")
    if user and (private_user or source.private):
        raise ValueError("Invalid subject")
    if (source.private or user or private_user) and (conversation != "personal" or trigger != "mention"):
        raise ValueError("Only a scene can set sharing or triggers")
    target = source
    if user or private_user:
        target = replace(source, actor=digest("user", str(user or private_user)), private=bool(private_user))
    # A scene-wide change must not inherit the administrator's personal restrictions.
    subjects = target.subjects if user else target.subjects[:1]
    key = subjects[-1]
    defaults = router.config.strategy_router_default_groups
    async with storage.edit(router.store, source.namespace) as db:
        rows = await storage.bindings(db, source.namespace, subjects)
        before = await _policy(db, target, defaults, rows, subjects)
        if names is not None:
            names = sorted(set(names))
            catalog = await storage.groups(db, source.namespace, names)
            if len(catalog) != len(names) or (len(names) > 1 and any(g.mode == "direct" for g in catalog.values())):
                raise ValueError("Invalid group selection")
            if batch != "off" and any(g.mode == "direct" for g in catalog.values()):
                raise ValueError("Direct routing cannot be batched")
            if (conversation == "shared" or batch == "scene") and any(
                not (r := router.registry.get(k)) or not r.spec.shareable for g in catalog.values() for k in g.routes
            ):
                raise ValueError("Route has not opted into sharing")
        proposed = RouteBinding(
            namespace=source.namespace,
            subject=key,
            groups=names,
            conversation=conversation,
            trigger=trigger,
            batch=batch,
        )
        rows[key] = proposed
        after = await _policy(db, target, defaults, rows, subjects)
        version = digest(
            key,
            before.version,
            after.version,
            conversation,
            trigger,
            batch,
            names,
            router.store.provider_id,
            router.config.strategy_router_enable_images,
        )
        if preview:
            return version, before, after
        if expected is not None and expected != version:
            raise ValueError("Binding or group changed")
        await storage.save_binding(db, proposed)
    await router.windows.invalidate(source.namespace)
    emit("configuration", "binding_saved", groups=names, conversation=conversation, trigger=trigger)
