import asyncio
from importlib.resources import files

from ...errors import ExtensionError
from ...extension import before_request


def instructions(package):
    return files(package).joinpath("prompt.md").read_text(encoding="utf-8")


class RequestBudget:
    """Share one retry across all HTTP stages of one selection."""

    def __init__(self):
        self.retried = False
        self.started = False

    async def run(self, call):
        while True:
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if self.started and (verify := before_request.get()):
                await verify()
            self.started = True
            try:
                return await call()
            except ExtensionError as exc:
                if self.retried or not exc.retryable:
                    raise
                self.retried = True
                await asyncio.sleep(exc.retry_after)
