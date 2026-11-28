"""gatecheck: a small, provider-agnostic framework for evaluating LLMs.

Pillars: task suites, deterministic + LLM-as-judge graders, regression gating,
and cost/latency tracking.
"""

__version__ = "0.3.0"

from .api import complete
from .providers import set_client
from .types import Completion

__all__ = ["Completion", "complete", "set_client", "__version__"]
