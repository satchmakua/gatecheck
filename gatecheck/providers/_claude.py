"""Request rules shared by the Claude providers (Anthropic API and Bedrock)."""

import re

# Claude models that reject `temperature` / `top_p` / `top_k` with a 400:
# Opus 4.7 and later, Sonnet 5 and later, Haiku 5 and later, and the Fable and
# Mythos lines. Older models (Haiku 4.5, Sonnet 4.6, Opus 4.6) still take them.
# Matches bare ids ("claude-opus-5-5") and Bedrock ids
# ("us.anthropic.claude-opus-4-8-...").
_NO_SAMPLING = re.compile(
    r"claude-(?:opus-4-[7-9]|opus-[5-9]|sonnet-[5-9]|haiku-[5-9]|fable|mythos)"
)


def accepts_sampling(model: str) -> bool:
    """Report whether a Claude model accepts sampling parameters such as `temperature`.

    Args:
        model: A bare or Bedrock Claude model id.

    Returns:
        False for the models that reject them with a 400, True otherwise.
    """
    return not _NO_SAMPLING.search(model)
