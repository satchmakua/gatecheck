"""Shared HTTP layer: one replaceable httpx client, and POST with retry and backoff.

Every provider sends through `get_client()`, so a caller can swap in its own client with
`set_client()`: one with a proxy or custom TLS, or one that records traffic (for example
`kinescope.http_client()`, which records each call so a run replays offline).

Hosted providers reach across the network, so a single transient failure -- a
rate limit, a 5xx, a dropped connection -- shouldn't fail an eval task outright.
`post_with_retries` retries those cases with exponential backoff while letting
deterministic client errors (a bad request, a missing key) fail fast.
"""

import time
from collections.abc import Callable
from typing import Any, cast

import httpx

# Status codes worth retrying: rate limiting and transient server errors.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})

# Transport failures worth retrying: timeouts, and connections that fail or drop. Errors a
# retry can't fix (a malformed request, an unsupported URL) fail at once instead.
RETRY_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
                httpx.ProxyError)

_client: httpx.Client | None = None


def get_client() -> httpx.Client:
    """Return the httpx client every provider sends through, creating it on first use.

    Returns:
        The shared client.
    """
    global _client
    if _client is None:
        _client = httpx.Client()
    return _client


def set_client(client: httpx.Client | None) -> None:
    """Send every provider call through `client` from now on.

    Args:
        client: The client to use, or None to go back to a default client.
    """
    global _client
    _client = client


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    """Read a numeric Retry-After header.

    Args:
        resp: The response to read.

    Returns:
        The seconds to wait, or None if the header is absent or not a number.
    """
    value = resp.headers.get("Retry-After", "")
    return float(value) if value.strip().isdigit() else None


def post_with_retries(
    url: str,
    *,
    max_retries: int = 3,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> httpx.Response:
    """POST through the shared client, retrying transient failures with backoff.

    Retries the transport errors in `RETRY_ERRORS` (timeouts, failed or dropped
    connections) and the status codes in `RETRY_STATUSES`. The delay doubles each attempt
    from `base_delay`; a numeric Retry-After header overrides it for that attempt. Every
    delay is capped at `max_delay`.

    Args:
        url: The URL to POST to.
        max_retries: Retries after the first attempt.
        base_delay: Seconds before the first retry.
        max_delay: The most any single wait can be, Retry-After included.
        sleep: The function that waits; tests pass a fake.
        **kwargs: Passed to `httpx.Client.post` unchanged (`json=`, `content=`,
            `headers=`, `timeout=`).

    Returns:
        The first 2xx response.

    Raises:
        httpx.HTTPStatusError: At once for a status that isn't worth retrying, or for the
            last retryable status once every attempt has failed.
        httpx.TransportError: The last transport error, once every attempt has failed.
    """  # noqa: DOC503 (the error raised at the end is always one of these)
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        delay = None
        try:
            resp = get_client().post(url, **kwargs)
        except RETRY_ERRORS as exc:
            last_exc = exc
        else:
            if resp.status_code not in RETRY_STATUSES:
                resp.raise_for_status()  # 2xx returns; anything else raises
                return resp
            last_exc = httpx.HTTPStatusError(
                f"{resp.status_code} {resp.reason_phrase}",
                request=resp.request, response=resp)
            delay = _retry_after_seconds(resp)

        if attempt >= max_retries:
            break
        if delay is None:
            delay = base_delay * (2 ** attempt)
        sleep(min(max_delay, delay))  # clamp backoff AND an untrusted Retry-After

    # At least one attempt always runs, so there is always an error to raise here.
    raise cast(Exception, last_exc)
