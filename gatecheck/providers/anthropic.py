"""Hosted provider for the Anthropic Messages API. Needs ANTHROPIC_API_KEY."""

import os
import time
from typing import Any

from .. import recording
from ..types import Completion
from ._claude import accepts_sampling
from ._http import post_with_retries
from .base import Provider


class AnthropicProvider(Provider):
    """Calls the Anthropic Messages API.

    Args:
        base_url: The API root.
        timeout: Seconds before one HTTP attempt times out.
        version: The `anthropic-version` header to send.
        max_retries: Retries for transient failures.

    Attributes:
        name: The provider id, "anthropic".
    """

    name = "anthropic"

    def __init__(self, base_url: str = "https://api.anthropic.com/v1",
                 timeout: float = 120, version: str = "2023-06-01",
                 max_retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.version = version
        self.max_retries = max_retries
        self.api_key = os.environ.get("ANTHROPIC_API_KEY")

    def available(self) -> bool:
        """Report whether ANTHROPIC_API_KEY is set.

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
        """Send messages to a Claude model.

        A system message becomes the request's top-level `system` field. `temperature` is
        sent only to the older models that still accept it.

        Args:
            model: The model name, such as `claude-haiku-4-5`.
            messages: Chat messages, each with a `role` and `content`.
            options: `max_tokens` (default 1024) and `temperature` are used.

        Returns:
            The response, with the text blocks joined.

        Raises:
            RuntimeError: If ANTHROPIC_API_KEY is not set (and no replay is running).
        """
        api_key = self.api_key or recording.placeholder_key()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        # Anthropic takes the system prompt as a separate top-level field.
        system = None
        conversation = []
        for m in messages:
            if m["role"] == "system":
                system = m["content"]
            else:
                conversation.append({"role": m["role"], "content": m["content"]})
        body: dict[str, Any] = {
            "model": model,
            "messages": conversation,
            "max_tokens": (options or {}).get("max_tokens", 1024),
        }
        if system:
            body["system"] = system
        # Current Claude models reject temperature, so it's sent only to the
        # older ones that still accept it.
        if options and "temperature" in options and accepts_sampling(model):
            body["temperature"] = options["temperature"]
        started = time.time()
        resp = post_with_retries(
            f"{self.base_url}/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": self.version,
                "content-type": "application/json",
            },
            json=body,
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
        data = resp.json()
        text = "".join(b.get("text", "") for b in data.get("content", [])
                       if b.get("type") == "text")
        usage = data.get("usage", {})
        return Completion(
            text=text,
            model=model,
            provider=self.name,
            prompt_tokens=usage.get("input_tokens", 0),
            completion_tokens=usage.get("output_tokens", 0),
            latency_s=round(time.time() - started, 3),
        )
