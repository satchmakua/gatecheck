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

import httpx

# Status codes worth retrying: rate limiting and transient server errors.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})

# Transport failures worth retrying: timeouts, and connections that fail or drop. Errors a
# retry can't fix (a malformed request, an unsupported URL) fail at once instead.
RETRY_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
                httpx.ProxyError)

_client = None


def get_client():
    """The httpx client every provider sends through, created on first use."""
    global _client
    if _client is None:
        _client = httpx.Client()
    return _client


def set_client(client):
    """Send every provider call through `client`; `None` restores the default client."""
    global _client
    _client = client


def _retry_after_seconds(resp):
    """Seconds to wait per a numeric Retry-After header, or None if absent."""
    value = resp.headers.get("Retry-After", "")
    return float(value) if value.strip().isdigit() else None


def post_with_retries(url, *, max_retries=3, base_delay=0.5, max_delay=8.0,
                      sleep=time.sleep, **kwargs):
    """POST `url` through the shared client, retrying transient failures with backoff.

    `kwargs` go to `httpx.Client.post` unchanged (`json=`, `content=`, `headers=`,
    `timeout=`). Retries on the transport errors in RETRY_ERRORS (timeouts, failed or
    dropped connections) and the status codes in RETRY_STATUSES, up to `max_retries` times.
    A numeric Retry-After header overrides the computed backoff for that attempt. A 2xx
    response is returned; a non-retryable status raises `httpx.HTTPStatusError`
    immediately. If every attempt fails, the last error is raised.
    """
    last_exc = None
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

    raise last_exc
