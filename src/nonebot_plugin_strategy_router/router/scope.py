import json
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from nonebot import get_bots
from nonebot_plugin_alconna.uniseg import SerializeFailed, get_message_id
from nonebot_plugin_uninfo.params import get_session


def digest(*parts) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Identity:
    scope: str
    event_key: str
    stable: bool

    actor: str | None = None
    policy: str | None = None
    shared: bool = False
    admin: bool = False


@dataclass(frozen=True, slots=True)
class Source:
    namespace: str
    scene: str
    actor: str
    private: bool
    thread: str
    session_type: str

    @classmethod
    async def resolve(cls, tenant, bot, event, *, kind=None):
        session = await get_session(bot, event)
        if (
            not session
            or getattr(session.user, "is_bot", False)
            or not session.user.id
            or session.user.id == session.self_id
            or ((sender := get_bots().get(str(session.user.id))) is not None and sender.adapter is bot.adapter)
            or not session.scene.id
        ):
            return None
        namespace = digest(tenant, session.adapter, session.scope, session.self_id)
        scene = session.scene
        parent = scene.parent
        key = digest(scene.type, scene.id, getattr(parent, "type", None), getattr(parent, "id", None))
        thread = getattr(event, "thread_id", None) or getattr(event, "message_thread_id", None)
        return cls(
            namespace,
            key,
            digest("user", str(session.user.id)),
            scene.is_private,
            digest(key, thread, kind or event.get_type()),
            scene.type.name.lower(),
        )

    @property
    def subjects(self):
        if self.private:
            return (self.actor,)
        return (self.scene, self.actor, digest(self.scene, self.actor))


def message_id(bot, event):
    try:
        return get_message_id(event.model_copy(), bot)
    except (SerializeFailed, NotImplementedError, AttributeError, TypeError, ValueError):
        return getattr(event, "message_id", None)


def identify(bot, event, source, policy, admin, explicit_id=None):
    kind = event.get_type()
    scope = digest("task", policy.history, None if policy.shared else source.actor)
    eid = explicit_id if explicit_id is not None else getattr(event, "event_id", None)
    if kind == "message" and eid is None:
        eid = message_id(bot, event)
    stable = eid is not None and str(eid).strip() != ""
    if not stable and kind == "notice":
        raise ValueError("Notice requires stable event id")
    return Identity(
        scope,
        digest(source.namespace, source.thread, source.actor, "id", eid) if stable else uuid4().hex,
        stable,
        source.actor,
        policy.version,
        policy.shared,
        admin,
    )
