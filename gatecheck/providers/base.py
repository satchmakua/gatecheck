"""Provider interface. A provider knows how to turn messages into a Completion."""

from abc import ABC, abstractmethod
from typing import Any

from ..types import Completion


class Provider(ABC):
    """A model backend that answers chat messages with a `Completion`.

    Attributes:
        name: The provider's id, the part of a model id before the colon.
    """

    name = "base"

    @abstractmethod
    def complete(
        self,
        model: str,
        messages: list[dict[str, str]],
        options: dict[str, Any] | None = None,
    ) -> Completion:
        """Send messages to a model and return its response.

        Args:
            model: The model name, without the provider prefix.
            messages: Chat messages, each with a `role` and `content`.
            options: Provider options such as `temperature` or `max_tokens`.

        Returns:
            The model's response, with token counts and latency.
        """
        ...

    def available(self) -> bool:
        """Report whether this provider is usable right now (server up, key present).

        Returns:
            True when a call could succeed.
        """
        return True
