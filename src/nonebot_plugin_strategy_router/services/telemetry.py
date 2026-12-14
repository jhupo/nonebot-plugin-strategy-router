import time
from collections import Counter

from nonebot import logger


class Telemetry:
    def __init__(self):
        self.counts = Counter()

    def record(self, phase, status, *, turn="", start=None):
        self.counts[phase, status] += 1
        elapsed = round(1000 * (time.monotonic() - start)) if start else 0
        logger.debug(
            "strategy-router phase={} result={} turn={} duration_ms={}",
            phase,
            status,
            turn[:12],
            elapsed,
        )
