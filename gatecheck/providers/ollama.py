"""Local provider backed by Ollama (http://localhost:11434). Free; no API key."""

import time
from typing import Any

from ..types import Completion
from ._http import get_client
from .base import Provider


class OllamaProvider(Provider):
    """Calls a local Ollama server's chat endpoint.

    Args:
        host: The Ollama server's address.
        timeout: Seconds before a call times out. Local models can be slow to load.

    Attributes:
        name: The provider id, "ollama".
    """

    name = "ollama"

    def __init__(self, host: str = "http://localhost:11434", timeout: float = 180) -> None:
        self.host = host.rstrip("/")
        self.timeout = timeout

    def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Send messages to a local model. Calls are not retried.

        Args:
            model: The model name and tag, such as `llama3.1:8b`.
            messages: Chat messages, each with a `role` and `content`.
            options: Passed to Ollama as its `options` unchanged.

        Returns:
            The response.
        """
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": False}
        if options:
            payload["options"] = options
        started = time.time()
        resp = get_client().post(f"{self.host}/api/chat", json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        return Completion(
            text=data["message"]["content"],
            model=model,
            provider=self.name,
            prompt_tokens=data.get("prompt_eval_count", 0),
            completion_tokens=data.get("eval_count", 0),
            latency_s=round(time.time() - started, 3),
        )

    def available(self) -> bool:
        """Report whether the Ollama server answers.

        Returns:
            True when the server responded to a model listing within 5 seconds.
        """
        try:
            get_client().get(f"{self.host}/api/tags", timeout=5).raise_for_status()
            return True
        except Exception:
            return False
