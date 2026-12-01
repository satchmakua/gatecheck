"""The public Python API: one model call through any registered provider."""

from typing import Any

from .providers import get_provider, parse_model_id
from .types import Completion


def complete(model_id: str, system: str | None, user: str, **options: Any) -> Completion:
    """Send one prompt to a model and return its completion.

    The call goes through the shared HTTP client, so `gatecheck.set_client()` controls
    how it reaches the network.

    Args:
        model_id: The model as `provider:model`, for example `openai:gpt-4o-mini`. A
            `python:module:function` id calls that function instead.
        system: An optional system prompt; None sends none.
        user: The user message.
        **options: Provider options such as `temperature` or `max_tokens`.

    Returns:
        The model's response, with token counts and latency.

    Example:
        >>> comp = complete("ollama:llama3.1:8b", None, "Say hi.")  # doctest: +SKIP
        >>> comp.text  # doctest: +SKIP
        'Hi!'
    """
    provider_name, model = parse_model_id(model_id)
    messages = [{"role": "user", "content": user}]
    if system is not None:
        messages.insert(0, {"role": "system", "content": system})
    return get_provider(provider_name).complete(model, messages, options or None)
