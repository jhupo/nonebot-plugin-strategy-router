"""Bounded operational metadata only; never log event bodies or exception messages."""

import time
from collections import Counter

from nonebot import logger


class Telemetry:
    def __init__(self):
        self.counts = Counter()

    def record(self, phase, status, *, turn="", route=None, start=None):
        self.counts[phase, status] += 1
        elapsed = round(1000 * (time.monotonic() - start)) if start is not None else 0
        if phase in {"failure", "recovery", "list_routes"}:
            level = "ERROR"
        elif phase == "retry" or status in {
            "failed",
            "provider_error",
            "timeout",
            "denied",
            "invalid",
            "busy",
            "unknown",
            "unavailable",
            "unsupported_status",
            "delivery_unknown",
            "held",
            "pending",
        }:
            level = "WARNING"
        elif phase in {"turn", "command", "control", "decision", "handler", "delivery"}:
            level = "INFO"
        else:
            level = "DEBUG"
        logger.log(
            level,
            "strategy-router phase={} result={} turn={} route={} duration_ms={}",
            phase,
            status,
            turn[:12] or "-",
            route or "-",
            elapsed,
        )
