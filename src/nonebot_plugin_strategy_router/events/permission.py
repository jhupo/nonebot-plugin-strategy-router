from uniperm import NodeSpec, declare, explain
from uniperm.subjects import resolve_context

from ..i18n import msg
from .identity import identify


def declare_nodes():
    declare(NodeSpec("router.use", description=msg.permission.use()))
    declare(NodeSpec("router.manage", description=msg.permission.manage()))


class Access:
    def __init__(self, bot, event, tenant):
        self.bot, self.event, self.tenant = bot, event, tenant
        self.context = None
        self.identity = None

    async def authenticate(self, text="", event_id=None):
        self.context = await resolve_context(self.bot, self.event)
        self.identity = identify(self.tenant, self.bot, self.event, self.context, text, event_id)
        return await self.allowed("router.use")

    async def allowed(self, node):
        decision = await explain(self.bot, self.event, node, context=self.context)
        return decision.allowed is True

    async def permits(self, spec):
        if spec.private_only and self.context.scene_type != "private":
            return False
        return await self.allowed(spec.permission_node)

    async def recheck(self):
        self.context = await resolve_context(self.bot, self.event)
        current = identify(
            self.tenant, self.bot, self.event, self.context, "", self.identity.event_key
        )
        return current.scope == self.identity.scope and await self.allowed("router.use")
