import httpx
import pytest

from gatecheck.providers import _http
from gatecheck.providers._http import get_client, post_with_retries, set_client


def resp(status=200, headers=None, json_data=None, url="http://x"):
    return httpx.Response(status, headers=headers or {}, json=json_data or {},
                          request=httpx.Request("POST", url))


class FakeClient:
    """Stands in for httpx.Client: `post` yields each queued Response or raises each queued
    exception, repeating the last item once the queue runs out."""

    def __init__(self, items):
        self.items = list(items)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.items[min(len(self.calls) - 1, len(self.items) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def fake(request):
    holder = {}

    def install(items):
        holder["client"] = FakeClient(items)
        set_client(holder["client"])
        return holder["client"]

    yield install
    set_client(None)


def test_returns_on_first_success(fake):
    client = fake([resp(200, json_data={"ok": 1})])
    r = post_with_retries("http://x", sleep=lambda *_: None)
    assert r.json() == {"ok": 1}
    assert len(client.calls) == 1


def test_retries_then_succeeds(fake):
    client = fake([resp(503), resp(200, json_data={"ok": 1})])
    r = post_with_retries("http://x", sleep=lambda *_: None)
    assert r.status_code == 200
    assert len(client.calls) == 2


def test_exhausts_retries_and_raises(fake):
    client = fake([resp(500)])
    with pytest.raises(httpx.HTTPStatusError):
        post_with_retries("http://x", max_retries=2, sleep=lambda *_: None)
    assert len(client.calls) == 3  # initial attempt + 2 retries


def test_does_not_retry_client_error(fake):
    client = fake([resp(400)])
    with pytest.raises(httpx.HTTPStatusError):
        post_with_retries("http://x", sleep=lambda *_: None)
    assert len(client.calls) == 1  # 4xx is not retried


def test_retries_connection_error(fake):
    client = fake([httpx.ConnectError("boom"), resp(200)])
    r = post_with_retries("http://x", sleep=lambda *_: None)
    assert r.status_code == 200
    assert len(client.calls) == 2


def test_retries_timeout(fake):
    client = fake([httpx.ReadTimeout("slow"), resp(200)])
    assert post_with_retries("http://x", sleep=lambda *_: None).status_code == 200
    assert len(client.calls) == 2


def test_exhausted_transport_errors_raise_the_last_one(fake):
    fake([httpx.ConnectError("boom")])
    with pytest.raises(httpx.ConnectError):
        post_with_retries("http://x", max_retries=1, sleep=lambda *_: None)


def test_honors_retry_after_header(fake):
    fake([resp(429, headers={"Retry-After": "2"}), resp(200)])
    slept = []
    post_with_retries("http://x", sleep=slept.append)
    assert slept == [2.0]


def test_retry_after_is_clamped_to_max_delay(fake):
    # a hostile / huge Retry-After must not hang the worker for an hour
    fake([resp(429, headers={"Retry-After": "3600"}), resp(200)])
    slept = []
    post_with_retries("http://x", max_delay=8.0, sleep=slept.append)
    assert slept == [8.0]  # clamped to max_delay, not 3600


def test_kwargs_reach_the_client(fake):
    client = fake([resp(200)])
    post_with_retries("http://x", json={"a": 1}, headers={"h": "v"}, timeout=7,
                      sleep=lambda *_: None)
    url, kwargs = client.calls[0]
    assert url == "http://x"
    assert kwargs == {"json": {"a": 1}, "headers": {"h": "v"}, "timeout": 7}


def test_bytes_body_is_sent_unchanged_as_content(fake):
    client = fake([resp(200)])
    post_with_retries("http://x", content=b"signed-bytes", sleep=lambda *_: None)
    assert client.calls[0][1]["content"] == b"signed-bytes"


def test_set_client_none_restores_default(fake):
    client = fake([resp(200)])
    assert get_client() is client
    set_client(None)
    restored = get_client()
    assert restored is not client
    assert isinstance(restored, httpx.Client)


def test_get_client_is_reused():
    set_client(None)
    try:
        assert get_client() is get_client()
    finally:
        set_client(None)


def test_no_requests_dependency_in_http_layer():
    assert not hasattr(_http, "requests")


@pytest.mark.parametrize("exc", [
    httpx.LocalProtocolError("illegal header value"),   # e.g. an API key with a newline
    httpx.UnsupportedProtocol("no scheme in url"),
])
def test_does_not_retry_errors_a_retry_cannot_fix(fake, exc):
    client = fake([exc, resp(200)])
    with pytest.raises(type(exc)):
        post_with_retries("http://x", sleep=lambda *_: None)
    assert len(client.calls) == 1


@pytest.mark.parametrize("exc", [
    httpx.RemoteProtocolError("server disconnected"),
    httpx.ProxyError("proxy refused"),
    httpx.ReadError("connection reset"),
])
def test_retries_dropped_connections(fake, exc):
    client = fake([exc, resp(200)])
    assert post_with_retries("http://x", sleep=lambda *_: None).status_code == 200
    assert len(client.calls) == 2
