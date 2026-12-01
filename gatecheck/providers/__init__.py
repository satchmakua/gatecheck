"""Provider registry and the 'provider:model' id parser."""

from typing import Any

from ._http import get_client, set_client
from .anthropic import AnthropicProvider
from .base import Provider
from .bedrock import BedrockProvider
from .gemini import GeminiProvider
from .ollama import OllamaProvider
from .openai import OpenAIProvider
from .python import PythonProvider

__all__ = ["Provider", "get_client", "get_provider", "parse_model_id", "set_client"]

_REGISTRY: dict[str, type[Provider]] = {
    "ollama": OllamaProvider,
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "gemini": GeminiProvider,
    "bedrock": BedrockProvider,
    "python": PythonProvider,  # your own code as the target: python:module.path:function
}

_cache: dict[str, Provider] = {}


def parse_model_id(model_id: str, default_provider: str = "ollama") -> tuple[str, str]:
    """Split a model id into its provider and model.

    A colon only separates the provider when what comes before it is a known provider;
    otherwise it's part of the model name (Ollama's tags).

    Args:
        model_id: The id, with or without a provider prefix.
        default_provider: The provider to assume when there is no prefix.

    Returns:
        The provider name and the model name.

    Example:
        >>> parse_model_id("openai:gpt-4o-mini")
        ('openai', 'gpt-4o-mini')
        >>> parse_model_id("ollama:llama3.1:8b")
        ('ollama', 'llama3.1:8b')
        >>> parse_model_id("llama3.1:8b")
        ('ollama', 'llama3.1:8b')
    """
    if ":" in model_id:
        head, rest = model_id.split(":", 1)
        if head in _REGISTRY:
            return head, rest
    return default_provider, model_id


def get_provider(name: str, **kwargs: Any) -> Provider:
    """Return the shared instance of a provider, creating it on first use.

    Args:
        name: A registered provider name ("openai", "python", ...).
        **kwargs: Constructor arguments, used only when the instance is created.

    Returns:
        The provider instance. Every call with the same name returns the same one.

    Raises:
        ValueError: If no provider has that name.
    """
    if name not in _REGISTRY:
        raise ValueError(f"unknown provider: {name!r}")
    if name not in _cache:
        _cache[name] = _REGISTRY[name](**kwargs)
    return _cache[name]
