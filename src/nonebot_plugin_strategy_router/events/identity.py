import json
from dataclasses import dataclass
from hashlib import sha256
from time import time

from nonebot_plugin_alconna.uniseg import SerializeFailed, get_message_id
from uniperm import PermContext


def digest(*parts) -> str:
    return sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class Identity:
    scope: str
    event_key: str
    stable: bool


def identify(
    tenant, bot, event, ctx: PermContext, raw_text: str, explicit_id: str | None = None
) -> Identity:
    if not ctx.session or not ctx.user_id or not ctx.scene_id or not ctx.scene_type:
        raise ValueError("Missing trusted identity")
    scene = ctx.session.scene
    parent = getattr(scene, "parent", None)
    thread = getattr(event, "thread_id", None)
    if thread is None:
        thread = getattr(event, "message_thread_id", None)
    kind = event.get_type()
    scope = digest(
        tenant,
        bot.adapter.get_name(),
        ctx.scope,
        bot.self_id,
        kind,
        ctx.scene_type,
        getattr(parent, "type", None),
        getattr(parent, "id", None),
        ctx.scene_id,
        thread,
        ctx.user_id,
    )
    eid = explicit_id if explicit_id is not None else getattr(event, "event_id", None)
    if kind == "message" and eid is None:
        eid = getattr(event, "message_id", None)
        if eid is None:
            try:
                eid = get_message_id(event, bot)
            except (SerializeFailed, NotImplementedError, AttributeError, TypeError, ValueError):
                eid = None
    stable = eid is not None and str(eid).strip() != ""
    if not stable and kind == "notice":
        raise ValueError("Notice requires stable event id")
    return Identity(
        scope,
        digest(scope, "id", eid) if stable else digest(scope, "weak", raw_text, int(time() // 3)),
        stable,
    )
