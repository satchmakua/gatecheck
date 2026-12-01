"""Token pricing for cost tracking.

Rates are USD per 1,000,000 tokens, as (input, output). The figures below were
taken from each provider's published pricing and verified on 2026-06-27 (the
current Claude models were added on 2026-11-28):

  - OpenAI:    https://openai.com/api/pricing/
  - Anthropic: https://platform.claude.com/docs/en/about-claude/models/overview
  - Google:    https://ai.google.dev/gemini-api/docs/pricing

Provider pricing changes over time -- re-check these against the pages above
periodically. Any model not listed here is priced at $0 by cost_usd() (as are
all local Ollama models), so add a row before relying on the dollar figures for
a model you actually run.
"""

PRICING: dict[str, tuple[float, float]] = {
    # OpenAI -- https://openai.com/api/pricing/
    "openai:gpt-4o": (2.50, 10.00),
    "openai:gpt-4o-mini": (0.15, 0.60),
    # Anthropic -- https://platform.claude.com/docs/en/about-claude/pricing
    "anthropic:claude-fable-5-2": (8.00, 40.00),
    "anthropic:claude-opus-5-5": (4.00, 20.00),
    "anthropic:claude-sonnet-5-5": (2.00, 10.00),
    # (claude-haiku-5-5 rate is the <=100k-token prompt tier; it rises to
    # 0.50 / 2.50 above that)
    "anthropic:claude-haiku-5-5": (0.10, 0.50),
    "anthropic:claude-opus-4-8": (5.00, 25.00),
    "anthropic:claude-sonnet-4-6": (3.00, 15.00),
    "anthropic:claude-haiku-4-5": (1.00, 5.00),
    # Google Gemini -- https://ai.google.dev/gemini-api/docs/pricing
    # (gemini-2.5-pro rate is the <=200k-token context tier; it rises above that)
    "gemini:gemini-2.5-pro": (1.25, 10.00),
    "gemini:gemini-2.5-flash": (0.30, 2.50),
    "gemini:gemini-2.5-flash-lite": (0.10, 0.40),
    # Amazon Bedrock (Anthropic models) -- https://aws.amazon.com/bedrock/pricing/
    # On-demand Bedrock pricing matches first-party Anthropic list price; verify
    # per region, and note ids may carry an inference-profile prefix (e.g. "us.").
    "bedrock:anthropic.claude-opus-4-8": (5.00, 25.00),
    "bedrock:anthropic.claude-sonnet-4-6": (3.00, 15.00),
    "bedrock:anthropic.claude-haiku-4-5": (1.00, 5.00),
}


def cost_usd(model_id: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Price one call from its token counts.

    Args:
        model_id: The normalized `provider:model` id.
        prompt_tokens: Input tokens the call used.
        completion_tokens: Output tokens the call used.

    Returns:
        The cost in USD, rounded to 6 places. Local (Ollama) models cost 0, and so does any
        model missing from `PRICING`, rather than a guess.
    """
    if model_id.startswith("ollama:") or ":" not in model_id:
        return 0.0  # local model => free
    rates = PRICING.get(model_id)
    if not rates:
        return 0.0  # unknown model => can't price; report 0 rather than guess
    per_in, per_out = rates
    return round(prompt_tokens / 1e6 * per_in + completion_tokens / 1e6 * per_out, 6)
