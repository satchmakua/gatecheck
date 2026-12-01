"""Core data structures shared across the harness."""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Completion:
    """One model response plus the bookkeeping needed for cost/latency tracking.

    Attributes:
        text: The response text. Empty when the provider returned no content.
        model: The model name, without the provider prefix.
        provider: The provider that answered ("openai", "anthropic", ...).
        prompt_tokens: Input tokens the call used, as the provider reported them.
        completion_tokens: Output tokens the call used, as the provider reported them.
        latency_s: Wall-clock seconds the call took.
        cost_usd: What the call cost, when the provider knows it (an application target
            priced from its own model calls). When None, the runner prices the tokens
            by model id.
    """

    text: str
    model: str
    provider: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    cost_usd: float | None = None


@dataclass
class GradeResult:
    """The verdict from a single grader.

    Attributes:
        grader: The grader's type, as named in the suite ("exact", "llm_judge", ...).
        passed: True or False for graders that decide; None for ones that can't
            (an unparseable judge response, say).
        score: The raw grader score where there is one (an LLM judge's 1-5).
        detail: A short human-readable reason for the verdict.
        metrics: Named numbers the grader measured, for reports to aggregate (the
            probability grader's Brier and log scores).
    """

    grader: str
    passed: bool | None = None
    score: float | None = None
    detail: str = ""
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass
class Task:
    """A single eval item: a prompt and the graders that judge its output.

    Attributes:
        id: The task's id, unique within its suite.
        prompt: The prompt sent to the model. For a task with an `input`, the JSON text
            of that input, for reports and graders.
        system: An optional system prompt.
        graders: Grader specs as written in the suite YAML, each with a `type`.
        expected: An optional expected answer, kept for reference.
        tags: Tags from the suite and the task, for cross-suite reporting.
        input: For application targets (`python:module:function`): any YAML value,
            handed to the function as it is.
    """

    id: str
    prompt: str
    system: str | None = None
    graders: list[dict[str, Any]] = field(default_factory=list)
    expected: Any = None
    tags: list[str] = field(default_factory=list)
    input: Any = None


@dataclass
class Suite:
    """A named group of related tasks.

    Attributes:
        name: The suite's name, from its YAML or its file name.
        description: A one-line description.
        tasks: The tasks, in file order.
        models: Model ids this suite runs against by default, or None to use the
            config's default models.
    """

    name: str
    description: str = ""
    tasks: list[Task] = field(default_factory=list)
    models: list[str] | None = None


@dataclass
class TaskResult:
    """The outcome of running one task against one model.

    For a single run (`samples == 1`) the verdict is derived from the graders. With
    repeated sampling (`samples > 1`), `pass_fraction` holds the share of runs that
    passed and the verdict is a majority vote (strictly > 0.5).

    Attributes:
        suite: The suite's name.
        task_id: The task's id.
        model: The full model id, `provider:model`.
        system: The system prompt sent, if any.
        prompt: The prompt sent.
        output: The model's response text.
        prompt_tokens: Input tokens used, summed over samples. Zero when served from a
            cache or a recording.
        completion_tokens: Output tokens used, summed over samples.
        cost_usd: USD cost of the task's calls, judge calls included.
        judge_cost_usd: The part of `cost_usd` spent on judge calls.
        latency_s: Seconds the model call took, averaged over samples.
        grades: One result per grader that ran.
        error: Why the task failed to run or grade, or None.
        samples: How many times the task ran.
        pass_fraction: With `samples > 1`, the share of runs that passed.
        cached: True when the output came from the completion cache.
        tags: The task's tags.
    """

    suite: str
    task_id: str
    model: str
    system: str | None = None
    prompt: str = ""
    output: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    latency_s: float = 0.0
    grades: list[GradeResult] = field(default_factory=list)
    error: str | None = None
    samples: int = 1
    pass_fraction: float | None = None
    cached: bool = False
    tags: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> bool | None:
        """Overall pass/fail.

        Single run: True if every deciding grader passed. Repeated sampling: a majority
        vote over the runs (`pass_fraction` > 0.5; a tie is not a pass). None when nothing
        decided (manual-review-only, say), False on a hard error.
        """
        if self.error:
            return False
        if self.samples > 1:
            return None if self.pass_fraction is None else self.pass_fraction > 0.5
        decided = [g.passed for g in self.grades if g.passed is not None]
        if not decided:
            return None
        return all(decided)
