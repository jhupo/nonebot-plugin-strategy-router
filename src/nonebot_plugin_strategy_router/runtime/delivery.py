import asyncio
from time import monotonic

from ..errors import StaleTurn
from ..storage import outbox
from .log import emit


class NotDelivered(Exception):
    """The sender guarantees nothing was delivered. Other errors are ambiguous."""


async def deliver(store, turn_id, sender, message):
    start = monotonic()
    attempts = 0

    def receipt_status(status, error=None):
        emit(
            "delivery",
            status,
            turn_id=turn_id,
            attempts=attempts,
            error=error,
            duration_ms=round((monotonic() - start) * 1000, 2),
            level="WARNING" if status in {"unknown", "pending"} else "INFO",
        )
        return status

    if not await outbox.take_reply(store, turn_id):
        return receipt_status("held")
    try:
        for attempt in range(2):
            try:
                await outbox.check_sending(store, turn_id)
                attempts += 1
                receipt = await sender(message)
                break
            except NotDelivered:
                if attempt:
                    await outbox.receipt(store, turn_id, "pending")
                    return receipt_status("pending")
                emit("delivery", "retry", level="WARNING", turn_id=turn_id, attempts=attempts, error="NotDelivered")
        mid = receipt.get("message_id") if isinstance(receipt, dict) else None
        await outbox.receipt(store, turn_id, "sent", mid)
        return receipt_status("sent")
    except StaleTurn:
        await outbox.receipt(store, turn_id, "cancelled")
        return receipt_status("cancelled")
    except asyncio.CancelledError:
        await outbox.receipt(store, turn_id, "unknown")
        receipt_status("unknown", "CancelledError")
        raise
    except Exception as exc:
        await outbox.receipt(store, turn_id, "unknown")
        return receipt_status("unknown", type(exc).__name__)
