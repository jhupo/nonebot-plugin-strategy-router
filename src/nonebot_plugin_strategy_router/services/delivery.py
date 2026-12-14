import asyncio

from ..errors import StaleTurn
from ..storage import outbox


class NotDelivered(Exception):
    """The sender guarantees nothing was delivered. Other errors are ambiguous."""


async def deliver(store, turn_id, sender, message):
    if not await outbox.take_reply(store, turn_id):
        return "held"
    try:
        for attempt in range(2):
            try:
                await outbox.check_sending(store, turn_id)
                receipt = await sender(message)
                break
            except NotDelivered:
                if attempt:
                    await outbox.receipt(store, turn_id, "pending")
                    return "pending"
        mid = receipt.get("message_id") if isinstance(receipt, dict) else None
        await outbox.receipt(store, turn_id, "sent", mid)
        return "sent"
    except StaleTurn:
        await outbox.receipt(store, turn_id, "cancelled")
        return "cancelled"
    except asyncio.CancelledError:
        await outbox.receipt(store, turn_id, "unknown")
        raise
    except Exception:
        await outbox.receipt(store, turn_id, "unknown")
        return "unknown"
