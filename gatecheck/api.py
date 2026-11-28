"""The public Python API: one model call through any registered provider."""

from .providers import get_provider, parse_model_id
from .types import Completion


def complete(model_id, system, user, **options) -> Completion:
    """Send one prompt to `model_id` ("provider:model") and return its Completion.

    `system` may be None. Keyword options (for example `temperature`, `max_tokens`) go to
    the provider as its options. The call goes through the shared HTTP client, so
    `gatecheck.set_client()` controls how it reaches the network.
    """
    provider_name, model = parse_model_id(model_id)
    messages = [{"role": "user", "content": user}]
    if system is not None:
        messages.insert(0, {"role": "system", "content": system})
    return get_provider(provider_name).complete(model, messages, options or None)
