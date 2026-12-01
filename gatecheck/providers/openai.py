"""Hosted provider for the OpenAI chat completions API. Needs OPENAI_API_KEY."""

import os
import time
from typing import Any

from .. import recording
from ..types import Completion
from ._http import post_with_retries
from .base import Provider


class OpenAIProvider(Provider):
    """Calls the OpenAI chat completions API.

    Only `temperature`, `seed` and `max_tokens` are passed through from the options.

    Args:
        base_url: The API root; change it for an OpenAI-compatible server.
        timeout: Seconds before one HTTP attempt times out.
        max_retries: Retries for transient failures.

    Attributes:
        name: The provider id, "openai".
    """

    name = "openai"

    def __init__(self, base_url: str = "https://api.openai.com/v1", timeout: float = 120,
                 max_retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.api_key = os.environ.get("OPENAI_API_KEY")

    def available(self) -> bool:
        """Report whether OPENAI_API_KEY is set.

        Returns:
            True when there is a key to send.
        """
        return bool(self.api_key)

    def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Send messages to an OpenAI model.

        Args:
            model: The model name, such as `gpt-4o-mini`.
            messages: Chat messages, each with a `role` and `content`.
            options: `temperature`, `seed` and `max_tokens` are sent; others are ignored.

        Returns:
            The response. Empty choices or null content (a content filter, say) give an
            empty text rather than an error.

        Raises:
            RuntimeError: If OPENAI_API_KEY is not set (and no replay is running).
        """
        api_key = self.api_key or recording.placeholder_key()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        body: dict[str, Any] = {"model": model, "messages": messages}
        if options:
            for k in ("temperature", "seed", "max_tokens"):
                if k in options:
                    body[k] = options[k]
        started = time.time()
        resp = post_with_retries(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=body,
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
        data = resp.json()
        choices = data.get("choices") or []
        # degrade to "" on empty choices / null content (e.g. content-filter),
        # matching the anthropic/gemini adapters instead of crashing
        text = (choices[0].get("message", {}).get("content") or "") if choices else ""
        usage = data.get("usage", {})
        return Completion(
            text=text,
            model=model,
            provider=self.name,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            latency_s=round(time.time() - started, 3),
        )
