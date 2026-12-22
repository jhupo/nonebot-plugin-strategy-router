import asyncio
from importlib.resources import files

from ...errors import ExtensionError
from ...extension import before_request
from ...runtime.log import timed


def instructions(package, name="prompt.md"):
    return files(package).joinpath(name).read_text(encoding="utf-8")


class RequestBudget:
    """Share one retry across all HTTP stages of one selection."""

    def __init__(self):
        self.retried = False
        self.started = False

    async def run(self, call, *, stage):
        attempt = 0
        while True:
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if self.started and (verify := before_request.get()):
                await verify()
            self.started = True
            attempt += 1
            with timed("request", stage=stage, attempt=attempt, level="DEBUG") as log:
                try:
                    response = await call()
                except ExtensionError as exc:
                    log.update(status_code=exc.status_code, retryable=exc.retryable)
                    if self.retried or not exc.retryable:
                        raise
                    self.retried = True
                    delay = exc.retry_after
                    log.update(result="retry", level="WARNING", delay_ms=delay * 1000)
                else:
                    log["result"] = "completed"
                    return response
            await asyncio.sleep(delay)
