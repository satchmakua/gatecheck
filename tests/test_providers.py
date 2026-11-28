import pytest

from gatecheck.providers import get_provider, parse_model_id
from gatecheck.providers.anthropic import AnthropicProvider
from gatecheck.providers.ollama import OllamaProvider


def test_parse_prefixed_id():
    assert parse_model_id("openai:gpt-4o-mini") == ("openai", "gpt-4o-mini")


def test_parse_keeps_model_tag_colon():
    # provider split happens once; the model's own tag colon is preserved
    assert parse_model_id("ollama:llama3.1:8b") == ("ollama", "llama3.1:8b")


def test_parse_bare_tag_colon_uses_default_provider():
    # "llama3.1" is not a registered provider, so this colon is a tag colon
    assert parse_model_id("llama3.1:8b") == ("ollama", "llama3.1:8b")


def test_parse_bare_id_uses_given_default():
    assert parse_model_id("gpt-4o", default_provider="openai") == ("openai", "gpt-4o")


def test_get_provider_returns_registered_instance():
    assert isinstance(get_provider("ollama"), OllamaProvider)
    assert isinstance(get_provider("anthropic"), AnthropicProvider)


def test_get_provider_is_cached():
    assert get_provider("ollama") is get_provider("ollama")


def test_get_provider_unknown_raises():
    with pytest.raises(ValueError):
        get_provider("nope")


class _OllamaFake:
    """A stand-in httpx client for Ollama's two endpoints."""

    def __init__(self, get_error=None):
        self.get_error = get_error
        self.posts = []

    def post(self, url, **kwargs):
        import httpx
        self.posts.append((url, kwargs))
        return httpx.Response(
            200, json={"message": {"content": "hi"}, "prompt_eval_count": 3, "eval_count": 1},
            request=httpx.Request("POST", url))

    def get(self, url, **kwargs):
        import httpx
        if self.get_error:
            raise self.get_error
        return httpx.Response(200, json={"models": []}, request=httpx.Request("GET", url))


@pytest.fixture
def shared_client():
    from gatecheck.providers import set_client

    def install(client):
        set_client(client)
        return client

    yield install
    set_client(None)


def test_ollama_uses_shared_client(shared_client):
    fake = shared_client(_OllamaFake())
    c = OllamaProvider().complete("m", [{"role": "user", "content": "x"}])
    assert (c.text, c.prompt_tokens, c.completion_tokens) == ("hi", 3, 1)
    url, kwargs = fake.posts[0]
    assert url == "http://localhost:11434/api/chat"
    assert kwargs["timeout"] == 180


def test_ollama_available_through_shared_client(shared_client):
    shared_client(_OllamaFake())
    assert OllamaProvider().available() is True


def test_ollama_unavailable_returns_false(shared_client):
    import httpx
    shared_client(_OllamaFake(get_error=httpx.ConnectError("refused")))
    assert OllamaProvider().available() is False
