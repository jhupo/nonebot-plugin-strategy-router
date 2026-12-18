class ExtensionError(Exception):
    """A failed request is not a no-match decision."""

    def __init__(
        self, reason: str, *, retryable: bool = False, retry_after: float = 0.2, status_code: int | None = None
    ):
        super().__init__(reason)
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after


class StaleTurn(Exception):
    """The conversation was cancelled or the lease expired."""


class Rejected(Exception):
    def __init__(self, status: str, key: str):
        super().__init__(key)
        self.key = key
        self.status = status
