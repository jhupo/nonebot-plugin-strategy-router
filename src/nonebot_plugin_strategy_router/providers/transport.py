import json

import httpx

from ..config import Config, builtin
from ..errors import ProviderError
from .base import Provider


def _unique(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError("Duplicate fields")
    return obj


def parse(raw):
    try:
        result = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except (ValueError, TypeError, RecursionError):
        raise ProviderError("Malformed JSON response") from None


class HTTPProvider(Provider):
    """Pool connections per selected backend, with no redirects or implicit retries."""

    def __init__(self, config: Config, backend: str, endpoint: str, *, transport=None):
        if builtin(config.strategy_router_provider) != backend:
            raise ProviderError("Provider does not match the selected configuration")
        try:
            baseurl, key = config.require_http_settings()
        except ValueError as exc:
            raise ProviderError(str(exc)) from None
        self.model = config.strategy_router_model
        self.url = str(baseurl).rstrip("/") + endpoint
        self.client = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {key.get_secret_value()}"},
            timeout=config.strategy_router_provider_timeout_seconds,
            follow_redirects=False,
            transport=transport,
            trust_env=config.strategy_router_trust_env,
        )

    async def post(self, payload: dict) -> dict:
        try:
            res = await self.client.post(self.url, json=payload)
        except httpx.TransportError:
            raise ProviderError("Transport unavailable", retryable=True) from None
        if res.status_code != 200:
            delay = res.headers.get("retry-after", "")
            raise ProviderError(
                f"HTTP {res.status_code}",
                retryable=res.status_code in (408, 429, 500, 502, 503, 504),
                retry_after=float(delay) if delay.isdecimal() else 0.2,
            )
        return parse(res.content)

    async def aclose(self):
        await self.client.aclose()
