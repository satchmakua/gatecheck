"""Hosted provider for the Google Gemini API. Needs GEMINI_API_KEY."""

import os
import time
from typing import Any

from .. import recording
from ..types import Completion
from ._http import post_with_retries
from .base import Provider


class GeminiProvider(Provider):
    """Calls the Gemini `generateContent` API.

    Args:
        base_url: The API root.
        timeout: Seconds before one HTTP attempt times out.
        max_retries: Retries for transient failures.

    Attributes:
        name: The provider id, "gemini".
    """

    name = "gemini"

    def __init__(self, base_url: str = "https://generativelanguage.googleapis.com/v1beta",
                 timeout: float = 120, max_retries: int = 3) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.api_key = os.environ.get("GEMINI_API_KEY")

    def available(self) -> bool:
        """Report whether GEMINI_API_KEY is set.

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
        """Send messages to a Gemini model.

        A system message becomes `systemInstruction`, and the assistant role is renamed
        "model", as Gemini expects.

        Args:
            model: The model name, such as `gemini-2.5-flash`.
            messages: Chat messages, each with a `role` and `content`.
            options: `temperature` and `max_tokens` are used.

        Returns:
            The response. A safety block or an empty response gives an empty text.

        Raises:
            RuntimeError: If GEMINI_API_KEY is not set (and no replay is running).
        """
        api_key = self.api_key or recording.placeholder_key()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        # Gemini takes the system prompt as a separate top-level field and names
        # the assistant role "model" rather than "assistant".
        system = None
        contents = []
        for m in messages:
            if m["role"] == "system":
                system = m["content"]
                continue
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})

        body: dict[str, Any] = {"contents": contents}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        gen = {}
        if options:
            if "temperature" in options:
                gen["temperature"] = options["temperature"]
            if "max_tokens" in options:
                gen["maxOutputTokens"] = options["max_tokens"]
        if gen:
            body["generationConfig"] = gen

        started = time.time()
        resp = post_with_retries(
            f"{self.base_url}/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key, "content-type": "application/json"},
            json=body,
            timeout=self.timeout,
            max_retries=self.max_retries,
        )
        data = resp.json()
        usage = data.get("usageMetadata", {})
        return Completion(
            text=_first_text(data),
            model=model,
            provider=self.name,
            prompt_tokens=usage.get("promptTokenCount", 0),
            completion_tokens=usage.get("candidatesTokenCount", 0),
            latency_s=round(time.time() - started, 3),
        )


def _first_text(data: dict[str, Any]) -> str:
    """Join the text parts of the first candidate.

    Args:
        data: The parsed response body.

    Returns:
        The text, or "" when there are no candidates (a safety block or an otherwise
        empty response), rather than raising.
    """
    candidates = data.get("candidates", [])
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts)
