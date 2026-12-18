"""Structured routing events. Only pass metadata, never messages or exception text."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from time import monotonic
from uuid import uuid4

from nonebot import logger

from ..errors import Rejected, StaleTurn

trace_id: ContextVar[str | None] = ContextVar("strategy_router_trace", default=None)


def emit(phase, result, *, level="INFO", **fields):
    fields = {"phase": phase, "result": result, "trace_id": trace_id.get() or fields.get("turn_id"), **fields}
    text = " ".join(f"{key}={value}" for key, value in fields.items() if value is not None)
    logger.bind(component="strategy-router", **fields).opt(depth=1).log(
        level, "strategy-router {}", text.replace("\r", r"\r").replace("\n", r"\n")
    )


@contextmanager
def timed(phase, *, level="INFO", **fields):
    start = monotonic()
    try:
        yield fields
    except (asyncio.CancelledError, StaleTurn):
        fields["result"] = "cancelled"
        raise
    except TimeoutError:
        level = "WARNING"
        fields["result"] = "timeout"
        raise
    except Rejected as exc:
        fields["result"] = exc.status
        raise
    except Exception as exc:
        level = "ERROR"
        fields.setdefault("result", "failed")
        fields["error"] = type(exc).__name__
        raise
    finally:
        emit(
            phase,
            fields.pop("result", "failed"),
            level=fields.pop("level", level),
            duration_ms=round((monotonic() - start) * 1000, 2),
            **fields,
        )


def received(bot, event, session_type="unknown"):
    emit("received", "received", adapter=bot.adapter.get_name(), event_type=event.get_type(), session_type=session_type)


def log_ignored(bot, event, reason):
    """Record an entry-point bypass without resolving a session or touching storage."""
    token = trace_id.set(uuid4().hex)
    try:
        received(bot, event)
        emit("admission", "ignored", reason=reason)
    finally:
        trace_id.reset(token)


def trace_dispatch(dispatch):
    @wraps(dispatch)
    async def traced(self, bot, event, **kwargs):
        token = trace_id.set(uuid4().hex)
        try:
            with timed("turn") as turn:
                result = await dispatch(self, bot, event, **kwargs)
                turn.update(
                    result=result.status,
                    accepted=result.accepted,
                    route=result.route_id,
                    task_id=result.task_id,
                    reason=result.reason,
                    turn_id=result.turn_id or None,
                    delivery=result.delivery,
                )
                if result.delivery is None and result.message is not None and not kwargs.get("send"):
                    emit("delivery", "delegated")
                return result
        finally:
            trace_id.reset(token)

    return traced
