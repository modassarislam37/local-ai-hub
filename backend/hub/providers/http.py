from __future__ import annotations

import httpx

from hub.providers.base import ProviderError

# Tests can install an httpx transport here to mock runtimes at the HTTP layer.
transport_override: httpx.AsyncBaseTransport | None = None


def make_client(base_url: str, timeout: float, connect_timeout: float,
                headers: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=httpx.Timeout(timeout, connect=connect_timeout),
        headers=headers or {},
        transport=transport_override,
    )


def to_provider_error(exc: Exception, what: str) -> ProviderError:
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, httpx.ConnectError):
        return ProviderError(f"{what}: cannot connect ({exc})", retryable=True)
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(f"{what}: timed out", retryable=True)
    if isinstance(exc, httpx.HTTPStatusError):
        body = exc.response.text[:300] if exc.response is not None else ""
        return ProviderError(
            f"{what}: HTTP {exc.response.status_code} {body}",
            retryable=exc.response.status_code >= 500,
        )
    return ProviderError(f"{what}: {exc}")
